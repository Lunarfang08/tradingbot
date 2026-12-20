from __future__ import annotations

import numpy as np
import pandas as pd

from shared.indicators import enrich, rsi
from shared.risk import RiskManager
from shared.signals import Side, evaluate


def _ohlcv(n: int = 120, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    price = 1.1000 + np.cumsum(rng.normal(0, 0.0003, size=n))
    high = price + rng.uniform(0.00005, 0.0004, size=n)
    low = price - rng.uniform(0.00005, 0.0004, size=n)
    open_ = np.roll(price, 1)
    open_[0] = price[0]
    idx = pd.date_range("2026-01-01", periods=n, freq="min", tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": price, "volume": 100},
        index=idx,
    )


def test_rsi_bounds():
    df = _ohlcv()
    values = rsi(df["close"], 14).dropna()
    assert values.min() >= 0
    assert values.max() <= 100


def test_enrich_columns():
    df = enrich(_ohlcv(), {"rsi_period": 14, "ema_fast": 9, "ema_slow": 21})
    for col in ("rsi", "ema_fast", "ema_slow", "bb_lower", "bb_upper"):
        assert col in df.columns


def test_evaluate_returns_signal():
    df = _ohlcv(200)
    sig = evaluate(
        df,
        {
            "rsi_period": 14,
            "rsi_oversold": 30,
            "rsi_overbought": 70,
            "ema_fast": 9,
            "ema_slow": 21,
            "bollinger_filter": False,
            "candle_pattern_filter": False,
        },
        binary=True,
    )
    assert sig.side in {Side.FLAT, Side.CALL, Side.PUT}


def test_risk_blocks_when_disabled():
    rm = RiskManager({"daily_trade_limit": 30, "consecutive_loss_stop": 3}, {"trading_enabled": False})
    d = rm.allow_trade()
    assert d.allowed is False
    assert d.reason == "trading_disabled"


def test_risk_consecutive_losses_do_not_halt():
    rm = RiskManager(
        {"daily_trade_limit": 30, "consecutive_loss_stop": 2, "daily_loss_limit_usd": 100},
        {"trading_enabled": True},
    )
    assert rm.allow_trade().allowed
    rm.record_result(-2)
    rm.record_result(-2)
    rm.record_result(-2)
    rm.state.halt_reason = "consecutive_loss_stop"
    d = rm.allow_trade()
    assert d.allowed is True
    assert d.reason == "ok"
    assert rm.state.consecutive_losses == 3
