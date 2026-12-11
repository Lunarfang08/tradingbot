import json
from datetime import datetime, timezone

import pandas as pd

from quotex.feed import QuotexFeed, parse_history_frame, parse_tick_frame

NOW = datetime(2026, 11, 18, 10, 31, 3, tzinfo=timezone.utc)
T0 = int(NOW.timestamp()) // 60 * 60  # current (forming) minute


def _frame(asset="EURUSD", n=5):
    # newest first; first row is the forming candle
    rows = [[T0 - 60 * i, 1.1, 1.1 + i * 1e-4, 1.1 + 2e-4, 1.1 - 1e-4, 10, T0 - 60 * i + 59] for i in range(n)]
    return b"\x04" + json.dumps({"asset": asset, "period": 60, "history": [], "candles": rows}).encode()


def test_parse_drops_forming_candle_and_sorts_oldest_first():
    asset, bars = parse_history_frame(_frame(n=5), now=NOW)
    assert asset == "EURUSD" and len(bars) == 4
    assert bars[0]["timestamp"] < bars[-1]["timestamp"]
    assert bars[-1]["timestamp"] == pd.to_datetime(T0 - 60, unit="s", utc=True)
    assert bars[-1]["close"] == 1.1001  # column order: open, close, high, low


def test_otc_history_keeps_instrument_identity_and_ignores_junk():
    asset, _ = parse_history_frame(_frame("GBPUSD_otc"), now=NOW)
    assert asset == "GBPUSD_OTC"
    assert parse_history_frame(b"\x04[[1,2,3]]") is None
    assert parse_history_frame(b"\xff\xfe") is None


def test_seed_fills_store_enough_for_warmup():
    feed = QuotexFeed(page=None)
    asset, bars = parse_history_frame(_frame(n=130), now=NOW)
    feed.seed_history(asset, bars)
    df = feed.store.get("EURUSD", min_bars=60)
    assert df is not None and len(df) == 129
    feed.seed_history(asset, bars)  # idempotent
    assert len(feed.store.get("EURUSD", min_bars=60)) == 129


def test_tick_frames_aggregate_into_closed_bars_and_last_price():

    f = b'\x04[["EURUSD",1794997752.263,1.0973,1]]'
    assert parse_tick_frame(f) == [("EURUSD", 1794997752.263, 1.0973)]
    assert parse_tick_frame(b'\x04[["EURUSD",4]]') == []

    feed = QuotexFeed(page=None)
    base = 1794997740  # minute boundary
    for dt, px in [(1, 1.10), (20, 1.12), (50, 1.09), (61, 1.11)]:  # last tick opens next minute
        feed._apply_tick("EURUSD", base + dt, px)
    # only the first minute is closed and in the store (1 bar < warm-up, but present)
    df = feed.store.get("EURUSD", min_bars=1)
    assert len(df) == 1
    bar = df.iloc[0]
    assert (bar.open, bar.high, bar.low, bar.close) == (1.10, 1.12, 1.09, 1.09)
    feed._last_tick["EURUSD"] = (datetime.now(timezone.utc).timestamp(), 1.11)
    assert feed.last_price("EURUSD") == 1.11
    feed._last_tick["EURUSD"] = (datetime.now(timezone.utc).timestamp() - 60, 1.11)
    assert feed.last_price("EURUSD") is None  # stale prices are refused


def test_closed_orders_parse_only_recent_demo_orders():
    from quotex.feed import parse_closed_orders_frame

    now_ts = int(NOW.timestamp())
    def row(**kw):
        base = {"id": "a", "amount": 2, "profit": -2, "openPrice": 1.1, "command": 1, "asset": "EURUSD",
                "isDemo": 1, "closeTimestamp": now_ts - 20, "refundTimestamp": None}
        base.update(kw); return base
    rows = [row(), row(id="old", closeTimestamp=now_ts - 86400), row(id="live", isDemo=0),
            row(id="w", profit=1.7, command=0), row(id="tie", refundTimestamp=now_ts, profit=0)]
    data = b"\x04" + json.dumps(rows).encode()
    evts = parse_closed_orders_frame(data, now=NOW)
    assert [e.trade_id for e in evts] == ["a", "w"]
    assert (evts[0].result, evts[0].direction, evts[0].pnl) == ("loss", "PUT", -2.0)
    assert (evts[1].result, evts[1].direction) == ("win", "CALL")


def test_just_opened_order_is_not_a_settlement():
    from quotex.feed import parse_closed_orders_frame

    now_ts = int(NOW.timestamp())
    opened = {"id": "x", "amount": 2, "profit": 1.56, "command": 0, "asset": "GBPUSD", "isDemo": 1,
              "closeTimestamp": now_ts + 60, "openTimestamp": now_ts, "refundTimestamp": None}
    assert parse_closed_orders_frame(b"\x04" + json.dumps([opened]).encode(), now=NOW) == []


def test_quotex_flat_receipt_repairs_only_the_matching_invalid_trade(tmp_path, monkeypatch):
    from agents.trade_watcher import TradeWatcher
    from quotex.feed import parse_closed_orders_frame
    from shared.ledger import Ledger

    monkeypatch.setenv("QUOTEX_ARCHIVE_DIR", str(tmp_path))
    now = datetime.now(timezone.utc)
    opened = int(now.timestamp()) - 75
    receipt = {"id": "flat", "asset": "EURUSD", "isDemo": 1, "amount": 1, "command": 1, "profit": 0,
               "openPrice": 1.1, "closePrice": 1.1, "openTimestamp": opened, "closeTimestamp": opened + 60}
    journal = tmp_path / "quotex_orders.jsonl"
    journal.write_text(json.dumps(receipt) + "\n")
    assert parse_closed_orders_frame(json.dumps([receipt]), now=now)[0].result == "flat"
    assert parse_closed_orders_frame(json.dumps([{**receipt, "closePrice": 1.2}]), now=now) == []
    ledger = Ledger(tmp_path / "ledger.db")
    for direction in ("PUT", "CALL"):
        ledger.record_trade(platform="quotex", asset="EURUSD", direction=direction, stake=1, result="invalid",
                            ts=datetime.fromtimestamp(opened, timezone.utc).isoformat(), idempotency_key=direction)
    watcher = TradeWatcher(ledger, "quotex")
    assert watcher.reconcile_quotex_flats(ledger.trades_df_rows("quotex")) == {"PUT"}
    assert {r["direction"]: r["result"] for r in ledger.trades_df_rows("quotex")} == {"PUT": "flat", "CALL": "invalid"}


def test_repeated_closed_frames_queue_each_order_once():
    feed = QuotexFeed(page=None)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    row = {"id": "o1", "amount": 2, "profit": -2, "command": 1, "asset": "EURUSD", "isDemo": 1,
           "closeTimestamp": now_ts - 5, "openTimestamp": now_ts - 65, "refundTimestamp": None}
    data = b"\x04" + json.dumps([row]).encode()
    feed._ingest_binary(data)
    feed._ingest_binary(data)
    assert len(feed.pop_settlements()) == 1


def test_seeded_bars_are_archived_once(tmp_path):
    import os
    feed = QuotexFeed(page=None)
    asset, bars = parse_history_frame(_frame(n=6), now=NOW)
    feed.seed_history(asset, bars)
    feed.seed_history(asset, bars)
    f = tmp_path / "archive" / "eurusd_1m.csv"
    lines = f.read_text().strip().splitlines()
    assert lines[0].startswith("timestamp,open") and len(lines) == 1 + len(bars)


def test_dom_fallback_rejects_implausible_price(tmp_path):

    class _Store:
        def update(self, *_a): self.updated = True
    feed = QuotexFeed(object(), store=_Store())
    feed._scrape_last_price = lambda: 5.0
    feed._bars["EURUSD"] = [{"timestamp": __import__("pandas").Timestamp("2026-01-01 00:00", tz="UTC"), "open": 1.09, "high": 1.09, "low": 1.09, "close": 1.09, "volume": 1.0}]
    feed.poll_dom_fallback("EURUSD")
    assert feed._bars["EURUSD"][-1]["close"] == 1.09 and len(feed._bars["EURUSD"]) == 1


def test_otc_quotes_do_not_replace_regular_pair_quotes(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTEX_ARCHIVE_DIR", str(tmp_path))
    feed = QuotexFeed(None)
    stamp = datetime.now(timezone.utc).timestamp()
    for asset, ts, price in parse_tick_frame(f'[["GBPUSD_otc",{stamp},1.2998],["GBPUSD",{stamp},1.294]]'):
        feed._apply_tick(asset, ts, price)
    assert feed.last_price("GBPUSD") == 1.294
    assert feed.last_price("GBP/USD (OTC)") == 1.2998


def test_otc_receipt_matches_only_the_otc_position():
    from agents.trade_watcher import matches_quotex_trade
    from quotex.feed import parse_closed_orders_frame

    opened = int(NOW.timestamp()) - 65
    receipt = {"id": "otc", "asset": "GBPUSD_otc", "isDemo": 1, "amount": 1,
               "command": 1, "profit": .8, "openPrice": 1.3, "openTimestamp": opened,
               "closeTimestamp": opened + 60}
    event, = parse_closed_orders_frame(json.dumps([receipt]), now=NOW)
    row = {"asset": "GBPUSD_OTC", "direction": "PUT", "stake": 1,
           "opened_at": datetime.fromtimestamp(opened, timezone.utc).isoformat()}
    assert matches_quotex_trade(row, {}, event)
    assert not matches_quotex_trade({**row, "asset": "GBPUSD"}, {}, event)


def test_demo_open_receipt_has_exact_symbol_direction_and_timing():
    from quotex.feed import QuotexFeed

    now = int(datetime.now(timezone.utc).timestamp())
    feed = QuotexFeed(None)
    receipt = dict(id="q1", asset="GBPUSD_otc", isDemo=1, amount=1, command=1, openPrice=1.3,
                   openTimestamp=now, closeTimestamp=now+60)
    feed._ingest_binary(json.dumps([receipt]).encode())
    assert feed.find_open_receipt("GBPUSD_OTC", "PUT", 1, "1m", now)["id"] == "q1"
    assert feed.find_open_receipt("GBPUSD", "PUT", 1, "1m", now) is None
    assert feed.find_open_receipt("GBPUSD_OTC", "CALL", 1, "1m", now) is None
    assert feed.find_open_receipt("GBPUSD_OTC", "PUT", 1, "1m", now+10) is None


def test_uncertain_demo_order_reconciles_once_from_exact_settlement(tmp_path):
    from agents.trade_watcher import TradeWatcher
    from quotex.feed import parse_closed_orders_frame
    from shared.ledger import Ledger

    stamp = int(NOW.timestamp()) - 65
    opened = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
    ledger = Ledger(tmp_path / "demo.db")
    ledger.claim_order_attempt("uncertain", "quotex", "GBPUSD_OTC", opened)
    ledger.record_quotex_uncertainty("uncertain", asset="GBPUSD_OTC", direction="PUT",
        stake=1, payout=85, expiry="1m", opened_at=opened, reason="agent_entry", decision_id=None)
    receipt = dict(id="broker", asset="GBPUSD_otc", isDemo=1, amount=1, command=1, openPrice=1.3,
                   openTimestamp=stamp, closeTimestamp=stamp+60, profit=.85)
    feed = QuotexFeed(None)
    feed._settlements.extend(parse_closed_orders_frame(json.dumps([receipt]), now=NOW))
    watcher = TradeWatcher(ledger, "quotex", quotex_feed=feed)
    assert watcher.poll()[0]["reconciled_uncertain"]
    assert not ledger.pending_order_attempts("quotex")
    assert ledger.trades_df_rows()[0]["pnl"] == .85
    feed._settlements.extend(parse_closed_orders_frame(json.dumps([receipt]), now=NOW))
    assert watcher.poll() == []
    assert len(ledger.trades_df_rows()) == 1
