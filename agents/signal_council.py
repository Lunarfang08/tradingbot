"""Agent 2 — SignalCouncil: multi-voter CALL/PUT/FLAT consensus."""

from __future__ import annotations

from typing import Any

import pandas as pd

from agents.types import CouncilResult, Side, Vote
from shared.indicators import (
    enrich,
    is_bearish_engulfing,
    is_bullish_engulfing,
    is_hammer,
    is_shooting_star,
)
from shared.signals import evaluate as base_evaluate
from shared.signals import Side as BaseSide


def _map_side(s: BaseSide | Side, binary: bool = True) -> Side:
    if isinstance(s, Side):
        return s
    if s == BaseSide.CALL or s == BaseSide.BUY:
        return Side.CALL if binary else Side.BUY
    if s == BaseSide.PUT or s == BaseSide.SELL:
        return Side.PUT if binary else Side.SELL
    return Side.FLAT


class SignalCouncil:
    def __init__(self, agents_cfg: dict, strategy_cfg: dict, weights: dict[str, float] | None = None):
        self.strategy_cfg = strategy_cfg
        voter_cfg = agents_cfg.get("voters", {})
        defaults = {
            k: float(v.get("weight", 0.25) if isinstance(v, dict) else v) for k, v in voter_cfg.items()
        }
        # Merge learned weights onto defaults so a single-voter collapse cannot wipe the council
        merged = dict(defaults)
        if weights:
            for k, v in weights.items():
                merged[k] = float(v)
        self.weights = merged
        total = sum(self.weights.values()) or 1.0
        self.weights = {k: v / total for k, v in self.weights.items()}

    def _vote_rsi_ema_bb(self, df: pd.DataFrame, binary: bool) -> Vote:
        # Force candle pattern off here; separate voter handles patterns
        cfg = dict(self.strategy_cfg)
        cfg["candle_pattern_filter"] = False
        sig = base_evaluate(df, cfg, binary=binary)
        side = _map_side(sig.side, binary=binary)
        conf = 0.0 if side == Side.FLAT else 0.75
        if side != Side.FLAT and sig.rsi is not None:
            # stronger when RSI extreme
            if side in {Side.CALL, Side.BUY} and sig.rsi < 35:
                conf = min(1.0, conf + 0.15)
            if side in {Side.PUT, Side.SELL} and sig.rsi > 65:
                conf = min(1.0, conf + 0.15)
        return Vote("rsi_ema_bb", side, conf, {"reason": sig.reason, "rsi": sig.rsi})

    def _vote_candle(self, df: pd.DataFrame, binary: bool) -> Vote:
        enriched = enrich(df, self.strategy_cfg)
        i = len(enriched) - 1
        bull = is_bullish_engulfing(enriched, i) or is_hammer(enriched, i)
        bear = is_bearish_engulfing(enriched, i) or is_shooting_star(enriched, i)
        if bull and not bear:
            return Vote("candle_pattern", Side.CALL if binary else Side.BUY, 0.65, {"pattern": "bullish"})
        if bear and not bull:
            return Vote("candle_pattern", Side.PUT if binary else Side.SELL, 0.65, {"pattern": "bearish"})
        return Vote("candle_pattern", Side.FLAT, 0.0, {"pattern": "none"})

    def _vote_mtf(self, df_fast: pd.DataFrame, df_slow: pd.DataFrame | None, binary: bool) -> Vote:
        if df_slow is None or len(df_slow) < 30:
            # degrade: use fast only EMA slope (slightly stronger so 2-voter packs can clear gate)
            en = enrich(df_fast, self.strategy_cfg)
            cur = en.iloc[-1]
            if cur["ema_fast"] > cur["ema_slow"] * 1.0001:
                return Vote("mtf_alignment", Side.CALL if binary else Side.BUY, 0.70, {"mode": "fast_only"})
            if cur["ema_fast"] < cur["ema_slow"] * 0.9999:
                return Vote("mtf_alignment", Side.PUT if binary else Side.SELL, 0.70, {"mode": "fast_only"})
            return Vote("mtf_alignment", Side.FLAT, 0.0, {"mode": "fast_only"})
        fast = enrich(df_fast, self.strategy_cfg).iloc[-1]
        slow = enrich(df_slow, self.strategy_cfg).iloc[-1]
        fast_bull = fast["ema_fast"] > fast["ema_slow"]
        slow_bull = slow["ema_fast"] > slow["ema_slow"]
        if fast_bull and slow_bull:
            return Vote("mtf_alignment", Side.CALL if binary else Side.BUY, 0.85, {"fast": "bull", "slow": "bull"})
        if (not fast_bull) and (not slow_bull):
            return Vote("mtf_alignment", Side.PUT if binary else Side.SELL, 0.85, {"fast": "bear", "slow": "bear"})
        return Vote("mtf_alignment", Side.FLAT, 0.2, {"fast": "bull" if fast_bull else "bear", "slow": "bull" if slow_bull else "bear"})

    def _vote_mean_reversion(self, df: pd.DataFrame, binary: bool) -> Vote:
        en = enrich(df, self.strategy_cfg)
        cur = en.iloc[-1]
        oversold = float(self.strategy_cfg.get("rsi_oversold", 40))
        overbought = float(self.strategy_cfg.get("rsi_overbought", 70))
        rsi = cur.get("rsi")
        # RSI extremes count even when bands are missing (Spot learning path)
        if rsi is not None and not pd.isna(rsi):
            rsi_f = float(rsi)
            if rsi_f <= oversold:
                return Vote(
                    "mean_reversion_band",
                    Side.CALL if binary else Side.BUY,
                    0.78,
                    {"touch": "rsi_oversold", "rsi": rsi_f},
                )
            if rsi_f >= overbought and not bool(self.strategy_cfg.get("long_only", False)):
                return Vote(
                    "mean_reversion_band",
                    Side.PUT if binary else Side.SELL,
                    0.78,
                    {"touch": "rsi_overbought", "rsi": rsi_f},
                )
        if pd.isna(cur.get("bb_lower")) or pd.isna(cur.get("bb_upper")):
            return Vote("mean_reversion_band", Side.FLAT, 0.0, {})
        close = float(cur["close"])
        lower = float(cur["bb_lower"])
        upper = float(cur["bb_upper"])
        mid = float(cur["bb_mid"])
        if close <= lower:
            return Vote("mean_reversion_band", Side.CALL if binary else Side.BUY, 0.7, {"touch": "lower"})
        if close >= upper and not bool(self.strategy_cfg.get("long_only", False)):
            return Vote("mean_reversion_band", Side.PUT if binary else Side.SELL, 0.7, {"touch": "upper"})
        # near mid = no edge
        if abs(close - mid) / max(mid, 1e-9) < 0.0005:
            return Vote("mean_reversion_band", Side.FLAT, 0.0, {"touch": "mid"})
        return Vote("mean_reversion_band", Side.FLAT, 0.1, {"touch": "inside"})

    def evaluate(
        self,
        df: pd.DataFrame,
        *,
        df_higher: pd.DataFrame | None = None,
        binary: bool = True,
    ) -> CouncilResult:
        if df is None or len(df) < 50:
            return CouncilResult(Side.FLAT, 0.0, [], None)

        closed = df.iloc[:-1] if len(df) > 50 else df
        higher = None
        if df_higher is not None and len(df_higher) > 30:
            higher = df_higher.iloc[:-1] if len(df_higher) > 30 else df_higher

        votes = [
            self._vote_rsi_ema_bb(closed, binary),
            self._vote_candle(closed, binary),
            self._vote_mtf(closed, higher, binary),
            self._vote_mean_reversion(closed, binary),
        ]

        # Accumulate weight and confidence mass per side
        weight_sum: dict[Side, float] = {Side.CALL: 0.0, Side.PUT: 0.0, Side.BUY: 0.0, Side.SELL: 0.0}
        conf_mass: dict[Side, float] = {Side.CALL: 0.0, Side.PUT: 0.0, Side.BUY: 0.0, Side.SELL: 0.0}
        for v in votes:
            w = self.weights.get(v.agent, 0.25)
            if v.side == Side.FLAT or v.confidence <= 0:
                continue
            weight_sum[v.side] += w
            conf_mass[v.side] += w * v.confidence

        call_w = weight_sum[Side.CALL] + weight_sum[Side.BUY]
        put_w = weight_sum[Side.PUT] + weight_sum[Side.SELL]
        call_mass = conf_mass[Side.CALL] + conf_mass[Side.BUY]
        put_mass = conf_mass[Side.PUT] + conf_mass[Side.SELL]

        # Spot long-only: ignore sell/put mass so dips can still form BUY setups
        long_only = bool(self.strategy_cfg.get("long_only", False)) and not binary
        if long_only:
            put_w = 0.0
            put_mass = 0.0

        if call_w <= 0 and put_w <= 0:
            side = Side.FLAT
            conf = 0.0
        elif call_w > put_w:
            side = Side.CALL if binary else Side.BUY
            # Weighted-average confidence of agreeing voters, scaled by coverage
            avg = call_mass / call_w
            coverage = min(1.0, call_w / 0.50)  # need ~half the council weight
            conf = avg * coverage
        elif put_w > call_w:
            side = Side.PUT if binary else Side.SELL
            avg = put_mass / put_w
            coverage = min(1.0, put_w / 0.50)
            conf = avg * coverage
        else:
            side = Side.FLAT
            conf = 0.0

        # Conflict penalty when both sides have meaningful weight
        if call_w >= 0.15 and put_w >= 0.15:
            conf *= 0.45

        bar_time = closed.index[-1] if hasattr(closed.index, "__getitem__") else None
        return CouncilResult(side=side, confidence=round(float(conf), 4), votes=votes, bar_time=bar_time)
