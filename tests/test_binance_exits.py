"""Binance exit level helpers."""

from __future__ import annotations

from binance.exits import levels_for_long, stop_limit_price


def test_levels_for_long():
    cfg = {"exits": {"stop_loss_percent": 2.0, "take_profit_percent": 4.0}}
    lv = levels_for_long(100.0, cfg)
    assert abs(lv.stop - 98.0) < 1e-9
    assert abs(lv.take - 104.0) < 1e-9


def test_stop_limit_buffer():
    assert stop_limit_price(100.0, buffer_pct=0.001) == 99.9
