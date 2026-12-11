"""Technical indicators used by STRATEGY.md (RSI, EMA, Bollinger, candles)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out = 100 - (100 / (1 + rs))
    return out.fillna(50.0)


def bollinger(
    series: pd.Series, period: int = 20, std: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series]:
    mid = series.rolling(period).mean()
    deviation = series.rolling(period).std(ddof=0)
    upper = mid + std * deviation
    lower = mid - std * deviation
    return lower, mid, upper


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["high"]
    low = df["low"]
    close = df["close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()


def is_bullish_engulfing(df: pd.DataFrame, i: int) -> bool:
    if i < 1:
        return False
    prev = df.iloc[i - 1]
    cur = df.iloc[i]
    prev_bear = prev["close"] < prev["open"]
    cur_bull = cur["close"] > cur["open"]
    engulfs = cur["open"] <= prev["close"] and cur["close"] >= prev["open"]
    return bool(prev_bear and cur_bull and engulfs)


def is_bearish_engulfing(df: pd.DataFrame, i: int) -> bool:
    if i < 1:
        return False
    prev = df.iloc[i - 1]
    cur = df.iloc[i]
    prev_bull = prev["close"] > prev["open"]
    cur_bear = cur["close"] < cur["open"]
    engulfs = cur["open"] >= prev["close"] and cur["close"] <= prev["open"]
    return bool(prev_bull and cur_bear and engulfs)


def is_hammer(df: pd.DataFrame, i: int) -> bool:
    cur = df.iloc[i]
    body = abs(cur["close"] - cur["open"])
    full = cur["high"] - cur["low"]
    if full <= 0:
        return False
    lower_wick = min(cur["open"], cur["close"]) - cur["low"]
    upper_wick = cur["high"] - max(cur["open"], cur["close"])
    return lower_wick >= 2 * body and upper_wick <= body and body / full <= 0.4


def is_shooting_star(df: pd.DataFrame, i: int) -> bool:
    cur = df.iloc[i]
    body = abs(cur["close"] - cur["open"])
    full = cur["high"] - cur["low"]
    if full <= 0:
        return False
    lower_wick = min(cur["open"], cur["close"]) - cur["low"]
    upper_wick = cur["high"] - max(cur["open"], cur["close"])
    return upper_wick >= 2 * body and lower_wick <= body and body / full <= 0.4


def enrich(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Add indicator columns expected by signals.py."""
    out = df.copy()
    close = out["close"]
    out["rsi"] = rsi(close, int(cfg.get("rsi_period", 14)))
    out["ema_fast"] = ema(close, int(cfg.get("ema_fast", 9)))
    out["ema_slow"] = ema(close, int(cfg.get("ema_slow", 21)))
    lower, mid, upper = bollinger(
        close,
        int(cfg.get("bollinger_period", 20)),
        float(cfg.get("bollinger_std", 2.0)),
    )
    out["bb_lower"] = lower
    out["bb_mid"] = mid
    out["bb_upper"] = upper
    return out
