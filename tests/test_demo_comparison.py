import json
from unittest.mock import MagicMock

import pytest

from agents.demo_comparison import PaperComparison, ReversalSignal
from agents.llm_oracle import OracleResult
from agents.types import Side
from binance.commissions import fill_commissions
from scripts.demo_comparison_report import report
from shared.ledger import Ledger
from shared import stats
from tests.test_demo_trade_agent import make_agent, NOW


def test_completed_reversal_once_until_neutral():
    s = ReversalSignal()
    for t, price, move in [(0, 100, 0), (59, 101, 2), (60, 102, 3), (119, 100.5, 1.5)]:
        assert s.tick("GBPUSD", t, price, move, 1, True) is None
    candidate = s.tick("GBPUSD", 120, 100.6, 1.1, 1, True)
    assert candidate.side == "PUT" and candidate.previous_close == 101 and candidate.confirming_close == 100.5
    assert s.tick("GBPUSD", 180, 100, 1.2, 1, True) is None
    s.tick("GBPUSD", 181, 100, 0.3, 1, True)
    s.tick("GBPUSD", 182, 101, 1.1, 1, True)
    assert s.setups[1].key != candidate.key and not s.setups[1].confirmed


def test_review_belongs_to_setup_and_pace_cannot_loosen_gate(tmp_path):
    agent = make_agent(tmp_path)
    agent.oracle.review_setup.return_value = OracleResult(True, "fall continues", 0.85)
    s = ReversalSignal()
    s.tick("BTC/USDT", 10, 100, -9, 4, False)
    def check(move, setup, minute=0):
        return agent.assess("BTC/USDT", Side.BUY, {"payout": None, "move_bps": move}, now=NOW.replace(hour=23, minute=minute), setup=setup)[0]
    assert check(-3.5, s.setups[-1]).reason == "below_move_threshold"
    assert check(-9, s.setups[-1]).llm_veto and check(-10, s.setups[-1]).llm_veto
    agent.oracle.review_setup.assert_called_once()
    s.tick("BTC/USDT", 11, 100, 0, 4, False)
    s.tick("BTC/USDT", 12, 99, -8, 4, False)
    agent.oracle.review_setup.return_value = OracleResult(False, "coherent", 0.8)
    assert check(-8, s.setups[-1]).context["review"] == "cooldown"
    assert check(-8, s.setups[-1], minute=30).approved and agent.oracle.review_setup.call_count == 2


def test_paper_expiry_and_restart_gaps_stay_out_of_broker_ledger(tmp_path):
    ledger = Ledger(tmp_path/"s.db")
    args = ledger, "quotex", {"stake": 1}, {}, 5
    book = PaperComparison(*args)
    for arm in ("baseline", "reversal", "veto"):
        book.enter(arm, "GBPUSD", "PUT", 0, 10, 80, "setup")
    book.last["GBPUSD"] = (0, 10, "ws")
    for t in range(10, 61, 10):
        book.mark("GBPUSD", t, 9, 9, "ws")
    book.enter("reversal", "GBPUSD", "PUT", 61, 10, 80, "new")
    PaperComparison(*args).mark("GBPUSD", 120, 11, 11, "ws")
    rows = report(ledger.path, 0)
    assert len(rows) == 3 and all(r[6] == .8 for r in rows)
    assert sum(r[-1] for r in rows) == 1
    assert ledger.trades_df_rows() == []


def test_fill_fee_conversion_and_missing_receipts():
    exchange = MagicMock()
    exchange.fetch_ohlcv.return_value = [[60000, 500]]
    def fill(currency, fee):
        return dict(qty="1", price="100", commission=fee, commissionAsset=currency)
    order = dict(filled=3, timestamp=65000, info={"fills":[fill("USDT", ".1"), fill("BTC", ".001"), fill("BNB", ".0002")]})
    assert sum(f["quote_value"] for f in fill_commissions(exchange, "BTC/USDT", order)) == pytest.approx(.3)
    assert fill_commissions(exchange, "BTC/USDT", {**order, "filled": 4}) is None
    exchange.fetch_ohlcv.return_value = [[0, 500]]
    assert fill_commissions(exchange, "BTC/USDT", order) is None


def test_binance_settles_net_once_and_dashboard_discloses_legacy_fees(tmp_path, monkeypatch):
    from tests.test_execution_reliability import _open_position
    ex, ledger, watcher = _open_position(tmp_path)
    meta = json.loads(ledger.list_open_trades("binance")[0]["meta_json"])
    meta["entry_commissions"] = [{"quote_value": .3}]
    ledger.update_open_metadata("entry", meta)
    ex.create_market_sell_order.return_value.update(info={"fills":[{"qty":".25", "price":"102",
                                                                   "commission":".3", "commissionAsset":"USDT"}]})
    result = watcher.poll()[0]
    assert result["result"] == "loss" and result["pnl"] == pytest.approx(-.1)
    assert watcher.poll() == []
    monkeypatch.setattr("shared.ledger.Ledger", lambda: ledger)
    monkeypatch.setattr(stats, "_is_today", lambda stamp: True)
    view = stats.platform_summary("binance")
    assert view["gross_pnl"] == .5 and view["net_pnl"] == -.1
    ledger.record_trade(platform="binance", result="win", pnl=.2, idempotency_key="legacy")
    view = stats.platform_summary("binance")
    assert view["fees_missing"] == 1 and view["net_pnl"] is None and view["gross_pnl"] == .7


def test_missing_commissions_recover_without_repeating_sell_or_callback(tmp_path):
    from tests.test_execution_reliability import _open_position
    ex, ledger, watcher = _open_position(tmp_path)
    meta = json.loads(ledger.list_open_trades("binance")[0]["meta_json"])
    meta["order_id"] = "buy"
    ledger.update_open_metadata("entry", meta)
    watcher.on_settled = MagicMock()
    assert watcher.poll()[0]["pnl"] == .5
    ex.fetch_order.side_effect = lambda oid, symbol: {"id":oid, "filled":.25, "info":{"fills":[
        {"qty":".25", "price":"100", "commission":".3", "commissionAsset":"USDT"}]}}
    assert watcher.poll() == []
    trade = ledger.trades_df_rows()[0]
    assert trade["result"] == "loss" and trade["pnl"] == pytest.approx(-.1)
    ex.create_market_sell_order.assert_called_once()
    watcher.on_settled.assert_called_once()


def test_cost_reference_excludes_forming_minute_and_resets_on_gap():
    signal = ReversalSignal()
    for minute in range(15):
        signal.tick("BTC/USDT", minute * 60, 100, 0, 4, False, bid=100 + minute)
    assert signal.reclaimable_bid is None
    signal.tick("BTC/USDT", 900, 100, 0, 4, False, bid=1000)
    assert signal.reclaimable_bid == 114
    signal.tick("BTC/USDT", 1020, 100, 0, 4, False, bid=100)
    assert signal.reclaimable_bid is None


def test_validation_requires_frozen_sessions_and_detects_positive_improvement(tmp_path):
    from datetime import timedelta
    from scripts.demo_comparison_report import validation

    ledger = Ledger(tmp_path/"validation.db")
    with ledger._connect() as db:
        for day in range(10):
            for trade in range(10):
                ts = (NOW + timedelta(days=day, minutes=trade)).timestamp()
                key = f"{day}-{trade}"
                db.execute("INSERT INTO demo_opportunities VALUES (?, 'binance','BTC/USDT','BUY',?, '{}')", (key, ts))
                for arm, pnl in [("v2_baseline", -.1), ("v2_cost", .2)]:
                    db.execute("""INSERT INTO demo_paper(platform,asset,side,arm,opened,closed,result,pnl,setup_key)
                               VALUES ('binance','BTC/USDT','BUY',?,?,?,'timeout',?,?)""", (arm, ts, ts + 60, pnl, key))
    early = validation(ledger.path, 0, NOW + timedelta(days=9))[0]
    assert not any(r["passes"] for r in early)
    rows, _, _, _ = validation(ledger.path, 0, NOW + timedelta(days=10))
    result = next(r for r in rows if r["arm"] == "v2_cost")
    assert result["passes"] and result["lower95"] == pytest.approx(3.0)
