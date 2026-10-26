"""Unit tests for Quotex WS candle/settlement parsers (no browser)."""

from __future__ import annotations

import json

from quotex.feed import (
    ingest_json_payload,
    looks_like_candle,
    looks_like_settlement,
    parse_candle_dict,
    parse_settlement_dict,
)


def test_looks_like_candle_ohlc():
    assert looks_like_candle({"open": 1, "high": 2, "low": 0.5, "close": 1.1, "symbol": "EURUSD"})
    assert looks_like_candle({"o": 1, "h": 2, "l": 0.5, "c": 1.1})
    assert not looks_like_candle({"price": 1.1})


def test_parse_candle_dict():
    bar = parse_candle_dict(
        {"open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15, "asset": "EUR/USD", "time": 1_700_000_000}
    )
    assert bar is not None
    assert bar["asset"] == "EURUSD"
    assert abs(bar["close"] - 1.15) < 1e-9


def test_settlement_win_loss():
    win = parse_settlement_dict({"id": "t1", "asset": "EURUSD", "profit": 1.6, "status": "win"})
    assert win is not None
    assert win.result == "win"
    assert win.pnl == 1.6
    loss = parse_settlement_dict({"ticket": "t2", "symbol": "GBPUSD", "pnl": -2.0, "result": "loss"})
    assert loss is not None
    assert loss.result == "loss"


def test_ingest_socket_io_style_frame():
    payload = '42["candle",{"open":1.0,"high":1.1,"low":0.9,"close":1.05,"symbol":"EURUSD","t":1700000000}]'
    candles, settlements = ingest_json_payload(payload)
    assert len(candles) == 1
    assert candles[0]["asset"] == "EURUSD"
    assert settlements == []


def test_ingest_settlement_frame():
    inner = {"id": "99", "pair": "EURUSD", "profit": 3.2, "win": True}
    payload = "42" + json.dumps(["deal-closed", inner])
    candles, settlements = ingest_json_payload(payload)
    assert candles == []
    assert len(settlements) == 1
    assert settlements[0].result == "win"
    assert looks_like_settlement(inner)
