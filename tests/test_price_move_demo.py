import json
import signal
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import ccxt
import pytest

from agents import orchestrator
from agents.llm_oracle import OracleResult
from binance.exits import PlacedExits
from quotex.executor import QuotexExecutor
from shared.ledger import Ledger


@pytest.fixture
def demo(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / "demo.db")
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(orchestrator, "Ledger", lambda: ledger)
    monkeypatch.setattr(orchestrator, "monotonic", lambda: clock.now)
    monkeypatch.setattr(orchestrator, "_notify", MagicMock())
    monkeypatch.setattr(ledger, "export_csv", MagicMock())
    original_load = orchestrator.load_yaml

    def load_config(path):
        cfg = original_load(path)
        if "price_move_demo" in cfg:
            cfg["price_move_demo"]["agent"].update(
                lookback_seconds=1,
                min_profit_probability=0,
                min_move_bps={**cfg["price_move_demo"]["agent"]["min_move_bps"], "binance": 4},
            )
            for plat in ("quotex", "binance", "exness"):
                if plat in (cfg.get("platforms") or {}):
                    cfg["platforms"][plat]["strategy_mode"] = "price_move"
        return cfg

    monkeypatch.setattr(orchestrator, "load_yaml", load_config)
    monkeypatch.setenv("LLM_PROVIDER", "none")
    return clock, ledger


def test_binance_waits_five_minutes_then_buys_and_sells_on_the_rise(demo, monkeypatch):
    clock, ledger = demo
    desk = orchestrator.Desk("binance", dry_run=False, price_move_demo=True)
    asset = "BTC/USDT"
    exchange = MagicMock()
    exchange.urls = {"api": {"private": "https://demo-api.binance.com/api/v3"}}
    exchange.amount_to_precision.side_effect = lambda symbol, amount: str(amount)
    exchange.fetch_balance.return_value = {"USDT": {"free": 100}, "BTC": {"free": 0.12}}
    exchange.fetch_order.return_value = {"status": "open", "filled": 0}
    exchange.create_market_buy_order.return_value = {
        "id": "buy", "status": "closed", "filled": 0.12, "average": 99.8,
    }
    exchange.create_market_sell_order.return_value = {
        "id": "sell", "status": "closed", "filled": 0.12, "average": 100.2,
    }
    desk.binance_exchange = desk.executor.binance_exchange = desk.watcher.binance_exchange = exchange
    protective = MagicMock(return_value=PlacedExits(sl_id="stop", mode="sl_watcher_tp", amount=0.12))
    monkeypatch.setattr("binance.exits.place_protective_exits", protective)

    def tick(at, price):
        clock.now = at
        exchange.fetch_ticker.return_value = {"last": price}
        return desk.step_asset(asset)

    assert tick(0, 100)["status"] == "price_warmup (300s left)"
    assert tick(299, 99.9)["status"] == "price_warmup (1s left)"
    exchange.create_market_buy_order.assert_not_called()
    exchange.create_market_sell_order.assert_not_called()

    entry = tick(300, 99.8)
    assert entry["side"] == "BUY" and entry["executed"]
    assert tick(301, 99.8)["status"] == "waiting_price_move"
    assert tick(302, 99.9)["reason"] == "below_estimated_exit_cost"
    assert tick(303, 100.2)["status"] == "exit_requested"
    exchange.create_market_buy_order.assert_called_once()
    protective.assert_called_once()
    assert not ledger.pending_order_attempts("binance")

    exchange.cancel_order.side_effect = ccxt.RequestTimeout("cancel status unknown")
    assert desk.watcher.poll() == []
    exchange.create_market_sell_order.assert_not_called()
    assert json.loads(ledger.list_open_trades("binance")[0]["meta_json"])["price_rise_exit"]
    exchange.cancel_order.side_effect = None
    assert tick(304, 100.1)["reason"] == "already_open"
    assert desk.watcher.poll()[0]["result"] == "win"
    assert exchange.create_market_sell_order.call_args.args[:2] == (asset, 0.12)
    exchange.create_market_sell_order.assert_called_once()
    assert not ledger.list_open_trades("binance")
    assert tick(305, 100.2)["reason"] == "no_spot_position"


@pytest.mark.parametrize("asset", ["EURUSD", "GBPUSD_OTC"])
def test_quotex_clicks_both_directions_at_one_dollar(demo, asset):
    clock, ledger = demo
    desk = orchestrator.Desk("quotex", dry_run=False, price_move_demo=True)
    assert asset in desk.assets
    market = MagicMock()
    market.detect_active_asset.return_value = asset
    market.read_payout_percent.return_value = 85
    feed = MagicMock()
    page = SimpleNamespace(url="https://quotex.com/en/demo-trade", evaluate=lambda *_: "DEMO ACCOUNT")
    broker = QuotexExecutor(page, desk.platform_cfg, market_data=market, feed=feed)
    broker.set_stake = MagicMock(return_value=True)
    broker._chart_unavailable = lambda: False
    broker._history_fingerprint = lambda: ""
    broker._trades_badge = lambda: 0
    broker._click_deal_button = MagicMock(return_value=True)
    broker._confirm_click = lambda *_: True
    desk.quotex_market, desk.quotex_feed = market, feed
    desk.executor.quotex_executor = broker

    def tick(at, price):
        clock.now = at
        feed.last_price.return_value = price
        return desk.step_asset(asset)

    assert tick(0, 1.1000)["status"] == "price_warmup (300s left)"
    assert tick(299, 1.1000)["status"] == "price_warmup (1s left)"
    broker._click_deal_button.assert_not_called()
    # ~4.5 bps down clears the safe Quotex min_move (3 bps); OTC still clears 0.15
    assert tick(300, 1.0995)["executed"]
    assert tick(301, 1.1002)["executed"]
    assert tick(302, 1.1003)["reason"] == "already_open"
    assert [c.args[0] for c in broker._click_deal_button.call_args_list] == ["CALL", "PUT"]
    assert broker.set_stake.call_args_list == [call(1.0), call(1.0)]
    assert {row["direction"] for row in ledger.list_open_trades("quotex")} == {"CALL", "PUT"}


def test_price_demo_does_not_trade_across_a_feed_gap_or_emergency_stop(demo):
    clock, _ = demo
    desk = orchestrator.Desk("binance", dry_run=False, price_move_demo=True)
    desk.binance_exchange = MagicMock()
    asset = "BTC/USDT"
    desk.binance_exchange.fetch_ticker.return_value = {"last": 100}
    desk.step_asset(asset)
    clock.now = 300
    desk.binance_exchange.fetch_ticker.return_value = {"last": 99.9}
    assert desk.step_asset(asset)["status"] == "waiting_price_move"
    clock.now += 1
    desk.risk.rm.shared_cfg = {"trading_enabled": True, "emergency_stop": True}
    desk.binance_exchange.fetch_ticker.return_value = {"last": 99.8}
    assert desk.step_asset(asset)["reason"] == "emergency_stop"
    desk.binance_exchange.create_market_buy_order.assert_not_called()


@pytest.mark.parametrize("args", [[], ["--continuous-demo"], ["--live-demo"],
                                  ["--live-demo", "--demo-target", "20"]])
def test_main_uses_price_demo_without_llm_keys(args, tmp_path, monkeypatch):
    from shared import process_lock

    monkeypatch.setattr("sys.argv", ["orchestrator", "--platform", "quotex", *args])
    monkeypatch.setattr(orchestrator, "load_env", lambda: None)
    monkeypatch.setattr(signal, "signal", MagicMock())
    monkeypatch.setattr(process_lock, "ROOT", tmp_path)
    desk = MagicMock()
    desk.return_value.run.return_value = 0
    monkeypatch.setattr(orchestrator, "Desk", desk)
    validate = MagicMock(side_effect=ValueError("No API key"))
    monkeypatch.setattr(orchestrator, "validate_llm_environment", validate)
    assert orchestrator.main() == 0
    desk.assert_called_once_with("quotex", dry_run=False, replay_csv=None, price_move_demo=True)
    validate.assert_not_called()


@pytest.mark.parametrize("platform,asset,side", [("quotex","GBPUSD","PUT"), ("binance","BTC/USDT","BUY")])
def test_promoted_reversal_uses_completed_bar_at_normal_entrypoint(demo, monkeypatch, platform, asset, side):
    clock, ledger = demo
    desk = orchestrator.Desk(platform, dry_run=False, price_move_demo=True)
    desk.demo_agent.entry_mode = "reversal"
    monkeypatch.setattr(orchestrator.time, "time", lambda: 1800000000 + clock.now)
    desk._submit_entry = MagicMock(side_effect=lambda a,d,t,r: {**r, "executed":True})
    desk.quotex_feed = MagicMock()
    desk.quotex_market = MagicMock()
    desk.quotex_market.detect_active_asset.return_value = asset
    desk.quotex_market.read_payout_percent.return_value = 85
    desk.binance_exchange = MagicMock()
    def tick(at, change):
        clock.now = at
        price = 100 + change * (1 if platform == "quotex" else -1)
        desk.quotex_feed.last_price.return_value = price
        desk.binance_exchange.fetch_ticker.return_value = {"last":price, "bid":price, "ask":price}
        return desk.step_asset(asset)
    for at in range(0, 350, 10):
        tick(at, 0)
    tick(350, .1)
    tick(359, .3)
    for at in range(360, 420, 10):
        tick(at, .2)
    desk._submit_entry.assert_not_called()
    assert tick(420, .2)["side"] == side
    desk._submit_entry.assert_called_once()
    assert not tick(421, .2).get("executed")
    with ledger._connect() as db:
        assert db.execute("select count(*) from demo_paper where arm='v2_reversal'").fetchone()[0] == 1


def test_quotex_otc_demo_trades_small_qualifying_moves(demo):
    clock, ledger = demo
    desk = orchestrator.Desk("quotex", dry_run=False, price_move_demo=True)
    asset = "GBPUSD_OTC"
    desk.quotex_market = MagicMock()
    desk.quotex_market.detect_active_asset.return_value = asset
    desk.quotex_market.read_payout_percent.return_value = 85
    desk.quotex_feed = MagicMock()
    desk._submit_entry = MagicMock(side_effect=lambda a, d, t, result: {**result, "executed": True})
    desk.demo_agent.review_available = MagicMock(return_value=True)
    desk.demo_agent.oracle.review_setup = MagicMock(return_value=OracleResult(True, "No reversal", 0.95))

    def tick(at, price):
        clock.now = at
        desk.quotex_feed.last_price.return_value = price
        return desk.step_asset(asset)

    tick(0, 1.29980)
    tick(299, 1.29980)
    assert tick(300, 1.29979)["reason"] == "below_move_threshold"
    desk._submit_entry.assert_not_called()
    entry = tick(301, 1.29976)
    assert entry["executed"] and entry["side"] == "CALL"
    assert entry["agent"]["threshold_bps"] == 0.15
    assert entry["agent"]["entry_review"] == "model advised skip"
    assert desk.demo_agent.min_move_bps("GBPUSD") == 3
    desk._submit_entry.assert_called_once()
    with ledger._connect() as db:
        assert db.execute("SELECT count(*) FROM demo_paper WHERE arm='fixed'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM demo_paper WHERE arm='veto'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM demo_paper WHERE arm='after_review'").fetchone()[0] == 0


def test_meta_gate_blocks_demo_entry_and_records_the_candidate(demo, monkeypatch):
    from agents.meta.recorder import CandidateRecorder

    clock, ledger = demo
    desk = orchestrator.Desk("binance", dry_run=False, price_move_demo=True)
    monkeypatch.setattr(orchestrator.time, "time", lambda: 1800000000 + clock.now)
    desk.binance_exchange = MagicMock()
    desk._submit_entry = MagicMock(side_effect=lambda a, d, t, result: {**result, "executed": True})
    gate = MagicMock()
    gate.model = {"model_id": "example", "validated_through": 0}
    gate.score.return_value = .2
    gate.blocks.side_effect = [True, False]
    gate.would_block.return_value = True
    desk.candidates = CandidateRecorder(ledger, "binance", desk.demo_paper, desk.market, {}, gate=gate)

    def tick(at, price):
        clock.now = at
        desk.binance_exchange.fetch_ticker.return_value = {"last": price, "bid": price - .01, "ask": price + .01}
        return desk.step_asset("BTC/USDT")

    try:
        tick(0, 100)
        tick(299, 100)
        assert tick(300, 99.9)["reason"] == "meta_gate"
        desk._submit_entry.assert_not_called()
        assert tick(301, 99.8)["executed"]
        desk._submit_entry.assert_called_once()
    finally:
        desk.candidates.close()
    with ledger._connect() as db:
        rows = db.execute("""SELECT decision_taken,skip_reason,gated,p_win FROM candidate_setups
                             ORDER BY ts""").fetchall()
    assert [tuple(row) for row in rows] == [(0, "meta_gate", 1, .2), (1, None, 0, .2)]


def test_binance_cost_and_rebound_are_paper_only(demo, monkeypatch):
    clock, ledger = demo
    desk = orchestrator.Desk("binance", dry_run=False, price_move_demo=True)
    monkeypatch.setattr(orchestrator.time, "time", lambda: 1800000000 + clock.now)
    desk._submit_entry = MagicMock(side_effect=lambda a, d, t, result: {**result, "executed": True})
    desk.binance_exchange = MagicMock()

    def tick(at, price):
        clock.now = at
        desk.binance_exchange.fetch_ticker.return_value = {"last": price, "bid": price - .01, "ask": price + .01}
        return desk.step_asset("BTC/USDT")

    for at in range(0, 900, 10):
        tick(at, 100)
    assert tick(900, 99)["executed"]
    for at in range(910, 960, 10):
        tick(at, 99.4)
    tick(959, 99.4)
    assert not tick(960, 99.4).get("executed")
    for at in range(970, 1020, 10):
        tick(at, 99.5)
    tick(1019, 99.5)
    assert not tick(1020, 99.5).get("executed")
    desk._submit_entry.assert_called_once()
    with ledger._connect() as db:
        arms = {r[0] for r in db.execute("SELECT arm FROM demo_paper")}
    assert {"v2_baseline", "v2_cost", "v2_cost_rebound"} <= arms
