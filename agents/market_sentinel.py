"""Agent 1 — MarketSentinel: regime, volatility, session context."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

from agents.types import MarketContext, Regime
from shared.indicators import atr, ema


def _adx(df: pd.DataFrame, period: int = 14) -> float:
    if len(df) < period + 2:
        return 0.0
    high = df["high"]
    low = df["low"]
    close = df["close"]
    up = high.diff()
    down = -low.diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - close.shift(1)).abs(),
            (low - close.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_s = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / atr_s.replace(0, np.nan)
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / atr_s.replace(0, np.nan)
    dx = (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan) * 100
    adx = dx.ewm(alpha=1 / period, adjust=False).mean()
    val = float(adx.iloc[-1]) if len(adx) else 0.0
    return 0.0 if np.isnan(val) else val


class MarketSentinel:
    def __init__(self, cfg: dict):
        self.cfg = cfg.get("regime", {})
        self.session_cfg = cfg.get("session", {})

    def evaluate(
        self,
        asset: str,
        df: pd.DataFrame,
        *,
        payout_percent: float | None = None,
    ) -> MarketContext:
        adx_period = int(self.cfg.get("adx_period", 14))
        atr_period = int(self.cfg.get("atr_period", 14))
        lookback = int(self.cfg.get("atr_lookback", 100))
        atr_series = atr(df, atr_period)
        cur_atr = float(atr_series.iloc[-1]) if len(atr_series) else 0.0
        window = atr_series.dropna().iloc[-lookback:]
        if len(window) >= 5:
            pct = float((window < cur_atr).mean() * 100)
        else:
            pct = 50.0
        adx_val = _adx(df, adx_period)

        chaos_pct = float(self.cfg.get("chaos_atr_percentile", 90))
        trend_min = float(self.cfg.get("trend_adx_min", 25))
        range_max = float(self.cfg.get("range_adx_max", 20))

        if pct >= chaos_pct:
            regime = Regime.CHAOS
        elif adx_val >= trend_min:
            regime = Regime.TREND
        elif adx_val <= range_max:
            regime = Regime.RANGE
        else:
            regime = Regime.UNKNOWN

        hour = datetime.now(timezone.utc).hour
        allowed = self.session_cfg.get("allowed_hours_utc") or list(range(24))
        session_ok = hour in allowed
        block_outside = bool(self.session_cfg.get("block_outside_session", False))
        block_chaos = bool(self.cfg.get("block_chaos", True))

        block = False
        reason = ""
        if block_chaos and regime == Regime.CHAOS:
            block = True
            reason = "chaos_regime"
        elif block_outside and not session_ok:
            block = True
            reason = "outside_session"

        # EMA slope hint for extras
        ef = ema(df["close"], 9)
        es = ema(df["close"], 21)
        extras = {
            "ema_fast": float(ef.iloc[-1]),
            "ema_slow": float(es.iloc[-1]),
            "hour_utc": hour,
        }
        return MarketContext(
            asset=asset,
            regime=regime,
            session_ok=session_ok,
            atr=cur_atr,
            atr_percentile=pct,
            adx=adx_val,
            payout_percent=payout_percent,
            block=block,
            block_reason=reason,
            extras=extras,
        )
