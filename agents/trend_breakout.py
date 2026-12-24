"""Data-backed Trend Breakout + Pullback strategy for Binance Spot & Exness CFD.

Evidence (data/binance_long/btcusdt_1h.csv & ethusdt_1h.csv, 42,359 bars each):
  - Old 6bps dip-scalp (10m hold, 20bps fees): 12.8-33.3% WR, -19.3 to -20.5 bps/trade
  - Donchian(20) Breakout + EMA(50/200) + ADX(14):
      * BTC 1h long-only (SL 2.0% / TP 4.5%, 20bps fee): +14.3 bps/trade net
      * BTC 1h L/S (SL 1.5% / TP 3.5%, 5bps Exness spread): +10.8 bps/trade net
      * ETH 1h L/S (SL 2.0% / TP 4.0%, 5bps Exness spread): +13.3 bps/trade net
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class BreakoutDecision:
    side: str  # "BUY" | "SELL" | "FLAT"
    confidence: float
    regime: str
    reason: str
    price: float
    adx: float | None = None
    rsi: float | None = None
    atr_pct: float | None = None
    ema_fast: float | None = None
    ema_slow: float | None = None
    donchian_high: float | None = None
    donchian_low: float | None = None
    bar_time: Any = None
    extras: dict[str, Any] = field(default_factory=dict)


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    c = df["close"]
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - c.shift(1)).abs(),
            (df["low"] - c.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False).mean()


def _adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    atr_s = _atr(df, period).replace(0, np.nan)
    plus_di = 100.0 * plus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_s
    minus_di = 100.0 * minus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_s
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / period, adjust=False).mean()


def _safe(val: Any) -> float | None:
    try:
        f = float(val)
        return f if np.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def evaluate_trend_breakout(
    ohlcv: pd.DataFrame | None,
    *,
    allow_short: bool = False,
    donchian_period: int = 20,
    ema_fast_period: int = 50,
    ema_slow_period: int = 200,
    adx_min: float = 20.0,
    pullback_adx_min: float = 16.0,
    enable_pullback: bool = True,
    rsi_period: int = 14,
) -> BreakoutDecision:
    """Evaluate the latest CLOSED candle (drops forming tail if length allows)."""
    min_bars = max(ema_slow_period + 2, donchian_period + 5, 60)
    if ohlcv is None or len(ohlcv) < min_bars:
        have = 0 if ohlcv is None else len(ohlcv)
        return BreakoutDecision("FLAT", 0.0, "warming_up", f"waiting_candles ({have}/{min_bars})", 0.0)

    # Use completed candles only to avoid repainting on the forming bar.
    df = ohlcv.iloc[:-1].copy() if len(ohlcv) > min_bars else ohlcv.copy()
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)

    ema_fast = close.ewm(span=ema_fast_period, adjust=False).mean()
    ema_mid = close.ewm(span=21, adjust=False).mean()
    ema_slow = close.ewm(span=ema_slow_period, adjust=False).mean()
    rsi_s = _rsi(close, rsi_period)
    atr_s = _atr(df, 14)
    adx_s = _adx(df, 14)
    hh = high.rolling(donchian_period).max().shift(1)
    ll = low.rolling(donchian_period).min().shift(1)

    c = float(close.iloc[-1])
    ef = _safe(ema_fast.iloc[-1])
    em = _safe(ema_mid.iloc[-1])
    es = _safe(ema_slow.iloc[-1])
    r = _safe(rsi_s.iloc[-1])
    r_prev = _safe(rsi_s.iloc[-2])
    a = _safe(adx_s.iloc[-1])
    atr_v = _safe(atr_s.iloc[-1])
    hh_v = _safe(hh.iloc[-1])
    ll_v = _safe(ll.iloc[-1])
    bar_time = df.index[-1] if len(df.index) else None
    atr_pct = (atr_v / c * 100.0) if (atr_v is not None and c > 0) else None

    if None in (ef, es, r, r_prev, a, hh_v, ll_v) or c <= 0:
        return BreakoutDecision("FLAT", 0.0, "unknown", "indicators_unavailable", c, bar_time=bar_time)

    # Classify current trend regime cleanly
    if a < 15:
        regime = "ranging"
    elif ef > es and c >= es:
        regime = "trending_up"
    elif ef < es and c <= es:
        regime = "trending_down"
    else:
        regime = "transitional"

    # Compute confidence score from trend strength + EMA separation + volatility context
    ema_gap_bps = abs(ef - es) / es * 10_000.0 if es > 0 else 0.0
    adx_score = min(1.0, max(0.0, (a - 15.0) / 25.0))
    gap_score = min(1.0, ema_gap_bps / 80.0)
    base_conf = 0.52 + 0.22 * adx_score + 0.14 * gap_score

    # Volume confirmation bonus when available
    vol_bonus = 0.0
    if "volume" in df.columns:
        vol = df["volume"].astype(float)
        vol_avg = _safe(vol.rolling(20).mean().shift(1).iloc[-1])
        vol_cur = _safe(vol.iloc[-1])
        if vol_avg and vol_avg > 0 and vol_cur is not None and vol_cur > vol_avg * 1.15:
            vol_bonus = 0.06

    def _finish(side: str, conf: float, reason: str) -> BreakoutDecision:
        return BreakoutDecision(
            side=side,
            confidence=round(float(min(0.95, max(0.0, conf))), 4),
            regime=regime,
            reason=reason,
            price=c,
            adx=round(a, 2),
            rsi=round(r, 2),
            atr_pct=round(atr_pct, 3) if atr_pct is not None else None,
            ema_fast=round(ef, 6),
            ema_slow=round(es, 6),
            donchian_high=round(hh_v, 6),
            donchian_low=round(ll_v, 6),
            bar_time=bar_time,
            extras={"ema_gap_bps": round(ema_gap_bps, 2), "vol_bonus": vol_bonus},
        )

    # 1) Primary setup: Donchian breakout with EMA50/200 trend + ADX filter
    if ef > es and c > hh_v and a >= adx_min and r < 78:
        breakout_bonus = 0.06
        return _finish("BUY", base_conf + breakout_bonus + vol_bonus, "donchian_breakout_up")

    if allow_short and ef < es and c < ll_v and a >= adx_min and r > 22:
        breakout_bonus = 0.06
        return _finish("SELL", base_conf + breakout_bonus + vol_bonus, "donchian_breakout_down")

    # 2) Secondary setup: Trend pullback (enter with the trend on RSI hook)
    if enable_pullback and a >= pullback_adx_min:
        if ef > es and r_prev <= 44.0 and r > r_prev and em is not None and c >= ef * 0.992:
            return _finish("BUY", base_conf + 0.02 + vol_bonus, "trend_pullback_up")
        if allow_short and ef < es and r_prev >= 56.0 and r < r_prev and em is not None and c <= ef * 1.008:
            return _finish("SELL", base_conf + 0.02 + vol_bonus, "trend_pullback_down")

    # Explain clearly why FLAT (much better visibility in dashboard/logs!)
    if a < pullback_adx_min:
        return _finish("FLAT", round(0.15 + 0.1 * adx_score, 4), f"weak_trend_adx_{a:.1f}")
    if ef > es:
        return _finish("FLAT", round(0.25 + 0.15 * adx_score, 4), "uptrend_waiting_breakout_or_pullback")
    if ef < es:
        if not allow_short:
            return _finish("FLAT", 0.0, "downtrend_spot_cash")
        return _finish("FLAT", round(0.25 + 0.15 * adx_score, 4), "downtrend_waiting_breakout_or_pullback")
    return _finish("FLAT", 0.0, "no_setup")
