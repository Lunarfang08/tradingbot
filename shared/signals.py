"""Signal engine implementing STRATEGY.md RSI + EMA confirmation rules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import pandas as pd

from shared.indicators import (
    enrich,
    is_bearish_engulfing,
    is_bullish_engulfing,
    is_hammer,
    is_shooting_star,
)


class Side(str, Enum):
    FLAT = "FLAT"
    CALL = "CALL"  # / BUY
    PUT = "PUT"  # / SELL
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class Signal:
    side: Side
    reason: str
    bar_time: object | None = None
    rsi: float | None = None
    ema_fast: float | None = None
    ema_slow: float | None = None


def _warmup_ok(df: pd.DataFrame, min_bars: int = 50) -> bool:
    return len(df) >= min_bars and not df.iloc[-1][["rsi", "ema_fast", "ema_slow"]].isna().any()


def _rsi_bullish(prev_rsi: float, cur_rsi: float, oversold: float) -> bool:
    crossed_up = prev_rsi <= oversold < cur_rsi
    rising_soft = cur_rsi < oversold + 5 and cur_rsi > prev_rsi
    return crossed_up or rising_soft


def _rsi_bearish(prev_rsi: float, cur_rsi: float, overbought: float) -> bool:
    crossed_down = prev_rsi >= overbought > cur_rsi
    falling_soft = cur_rsi > overbought - 5 and cur_rsi < prev_rsi
    return crossed_down or falling_soft


def _ema_bullish(df: pd.DataFrame, i: int) -> bool:
    cur = df.iloc[i]
    if cur["ema_fast"] <= cur["ema_slow"]:
        # Allow cross within last 2 closed candles ending at i
        for j in range(max(1, i - 1), i + 1):
            a = df.iloc[j - 1]
            b = df.iloc[j]
            if a["ema_fast"] <= a["ema_slow"] and b["ema_fast"] > b["ema_slow"]:
                return True
        return False
    # Fast already above slow — require recent cross within last 2 bars
    for j in range(max(1, i - 1), i + 1):
        a = df.iloc[j - 1]
        b = df.iloc[j]
        if a["ema_fast"] <= a["ema_slow"] and b["ema_fast"] > b["ema_slow"]:
            return True
    return cur["ema_fast"] > cur["ema_slow"]


def _ema_bearish(df: pd.DataFrame, i: int) -> bool:
    cur = df.iloc[i]
    if cur["ema_fast"] >= cur["ema_slow"]:
        for j in range(max(1, i - 1), i + 1):
            a = df.iloc[j - 1]
            b = df.iloc[j]
            if a["ema_fast"] >= a["ema_slow"] and b["ema_fast"] < b["ema_slow"]:
                return True
        return False
    for j in range(max(1, i - 1), i + 1):
        a = df.iloc[j - 1]
        b = df.iloc[j]
        if a["ema_fast"] >= a["ema_slow"] and b["ema_fast"] < b["ema_slow"]:
            return True
    return cur["ema_fast"] < cur["ema_slow"]


def _bb_bullish(df: pd.DataFrame, i: int, lookback: int = 3) -> bool:
    start = max(0, i - max(lookback, 1) + 1)
    window = df.iloc[start : i + 1]
    return bool(((window["low"] <= window["bb_lower"]) | (window["close"] <= window["bb_lower"])).any())


def _bb_bearish(df: pd.DataFrame, i: int, lookback: int = 3) -> bool:
    start = max(0, i - max(lookback, 1) + 1)
    window = df.iloc[start : i + 1]
    return bool(((window["high"] >= window["bb_upper"]) | (window["close"] >= window["bb_upper"])).any())


def evaluate(
    ohlcv: pd.DataFrame,
    strategy_cfg: dict,
    *,
    binary: bool = True,
) -> Signal:
    """Evaluate the latest *closed* candle. Pass a frame that excludes the forming candle."""
    if ohlcv is None or len(ohlcv) < 5:
        return Signal(Side.FLAT, "insufficient_bars")

    df = enrich(ohlcv, strategy_cfg)
    if not _warmup_ok(df):
        return Signal(Side.FLAT, "warmup")

    i = len(df) - 1
    cur = df.iloc[i]
    oversold = float(strategy_cfg.get("rsi_oversold", 30))
    overbought = float(strategy_cfg.get("rsi_overbought", 70))
    use_bb = bool(strategy_cfg.get("bollinger_filter", True))
    use_candle = bool(strategy_cfg.get("candle_pattern_filter", False))
    # RSI may lead EMA; require RSI condition within lookback (default 12 bars)
    rsi_lookback = int(strategy_cfg.get("rsi_lookback_bars", 12))
    bb_lookback = int(strategy_cfg.get("bollinger_lookback_bars", rsi_lookback))

    def rsi_bull_recent() -> bool:
        start = max(1, i - rsi_lookback + 1)
        for j in range(start, i + 1):
            if _rsi_bullish(float(df.iloc[j - 1]["rsi"]), float(df.iloc[j]["rsi"]), oversold):
                return True
        return False

    def rsi_bear_recent() -> bool:
        start = max(1, i - rsi_lookback + 1)
        for j in range(start, i + 1):
            if _rsi_bearish(float(df.iloc[j - 1]["rsi"]), float(df.iloc[j]["rsi"]), overbought):
                return True
        return False

    bull = (
        rsi_bull_recent()
        and _ema_bullish(df, i)
        and (not use_bb or _bb_bullish(df, i, bb_lookback))
        and (
            not use_candle
            or is_bullish_engulfing(df, i)
            or is_hammer(df, i)
        )
    )
    bear = (
        rsi_bear_recent()
        and _ema_bearish(df, i)
        and (not use_bb or _bb_bearish(df, i, bb_lookback))
        and (
            not use_candle
            or is_bearish_engulfing(df, i)
            or is_shooting_star(df, i)
        )
    )

    bar_time = cur.name if hasattr(cur, "name") else None
    meta = dict(
        bar_time=bar_time,
        rsi=float(cur["rsi"]),
        ema_fast=float(cur["ema_fast"]),
        ema_slow=float(cur["ema_slow"]),
    )

    if bull and bear:
        return Signal(Side.FLAT, "conflicting", **meta)
    if bull:
        side = Side.CALL if binary else Side.BUY
        return Signal(side, "rsi_ema_bullish", **meta)
    if bear:
        if binary:
            return Signal(Side.PUT, "rsi_ema_bearish", **meta)
        if strategy_cfg.get("long_only", False):
            return Signal(Side.FLAT, "long_only_skip_short", **meta)
        return Signal(Side.SELL, "rsi_ema_bearish", **meta)
    return Signal(Side.FLAT, "no_setup", **meta)
