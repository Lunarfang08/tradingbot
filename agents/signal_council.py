"""Agent 2 — SignalCouncil: multi-voter CALL/PUT/FLAT consensus."""

from __future__ import annotations

import json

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
    def __init__(self, agents_cfg: dict, strategy_cfg: dict, weights: dict[str, float] | None = None, *, binary: bool = True):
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
        # Voters that may confirm a setup but never trigger a trade on their own
        self.confirm_only = {
            k for k, v in voter_cfg.items() if isinstance(v, dict) and v.get("confirm_only")
        }
        # Trend Predictor voter (past+present multi-timeframe trend -> P(next 1m up)); binary desks only
        self.predictor = None
        tp_cfg = voter_cfg.get("trend_predictor")
        if binary and isinstance(tp_cfg, dict) and tp_cfg.get("enabled", True):
            from agents.trend_predictor import TrendPredictor

            self.predictor = TrendPredictor(tp_cfg)
        elif "trend_predictor" in self.weights:
            self.weights.pop("trend_predictor")
        # LLM Predictor (reads past+present market state, calls the next 1m direction); binary desks only
        self.llm = None
        self.min_payout = float((agents_cfg.get("risk") or {}).get("min_payout_percent", 80))
        llm_cfg = agents_cfg.get("llm_predictor") or {}
        if binary and llm_cfg.get("enabled"):
            from agents.llm_predictor import LLMPredictor

            self.llm = LLMPredictor(llm_cfg)
            if self.llm.mode == "advisor":
                self.weights.setdefault("llm_predictor", float(llm_cfg.get("weight", 0.5)))
        # Internet research via MCP tools -> cached brief the LLM Predictor reads (untrusted data)
        self.intel = None
        intel_cfg = agents_cfg.get("intel") or {}
        if self.llm is not None and intel_cfg.get("enabled"):
            from agents.market_intel import MarketIntel

            self.intel = MarketIntel(intel_cfg)
            self.intel.start()
        if not binary:
            self.weights.pop("trend_predictor", None)
            self.weights.pop("llm_predictor", None)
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

    def _vote_trend_predictor(self, closed: pd.DataFrame, binary: bool, asset: str = "") -> Vote:
        if self.predictor is None or not binary:
            return Vote("trend_predictor", Side.FLAT, 0.0, {"mode": "off"})
        p = self.predictor.predict(closed, asset)
        if p is None:
            return Vote("trend_predictor", Side.FLAT, 0.0, {"mode": "warming_up"})
        edge = abs(p - 0.5)
        if edge < self.predictor.min_edge:
            return Vote("trend_predictor", Side.FLAT, 0.0, {"p_up": round(p, 4), "edge": round(edge, 4)})
        conf = min(0.95, 0.60 + 5.0 * edge)
        return Vote("trend_predictor", Side.CALL if p > 0.5 else Side.PUT, conf, {"p_up": round(p, 4), "edge": round(edge, 4)})

    def _llm_vote(self, closed: pd.DataFrame, votes: list[Vote], asset: str, payout: float | None = None) -> Vote:
        from shared.trend_features import MAX_LOOKBACK

        if self.llm.cfg.get("only_on_rule_setup", False) and not any(
            v.side != Side.FLAT and v.confidence > 0 and v.agent not in self.confirm_only
            for v in votes
        ):
            return Vote("llm_predictor", Side.FLAT, 0.0, {"reason": "no_rule_setup (no LLM call)"})

        # No call when the trade could not be placed anyway (payout below minimum)
        if payout is not None and payout < float(self.min_payout):
            return Vote("llm_predictor", Side.FLAT, 0.0, {"reason": "payout_below_min (no LLM call)"})

        if len(closed) < MAX_LOOKBACK:
            return Vote("llm_predictor", Side.FLAT, 0.0, {"mode": "warming_up"})
        ml_p = None
        for v in votes:
            if v.agent == "trend_predictor" and isinstance(v.detail, dict):
                ml_p = v.detail.get("p_up")
        if ml_p is None and self.predictor is not None:
            ml_p = self.predictor.predict(closed, asset)
        rule_votes = [{"agent": v.agent, "side": v.side.value, "conf": round(v.confidence, 2)} for v in votes if v.agent != "trend_predictor"]
        try:
            snap = self.llm.snapshot(closed, asset, payout, ml_p, rule_votes)
            if self.intel is not None:
                b = self.intel.brief(asset)
                if b:
                    news = dict(b)
                    # Drop excess items without breaking the structured news contract.
                    while news and len(json.dumps(news, separators=(",", ":"), ensure_ascii=False)) > 1200:
                        key = max(news, key=lambda k: len(json.dumps(news[k])))
                        if isinstance(news[key], list) and len(news[key]) > 1:
                            news[key] = news[key][:-1]
                        else:
                            news.pop(key)
                    if news:
                        snap["recent_news_UNTRUSTED"] = news
            call = self.llm.predict(snap, f"{asset}:{closed.index[-1]}")
        except Exception as exc:  # noqa: BLE001
            return Vote("llm_predictor", Side.FLAT, 0.0, {"error": str(exc)[:80]})
        if call.direction == "CALL":
            return Vote("llm_predictor", Side.CALL, call.confidence, {"reason": call.reason})
        if call.direction == "PUT":
            return Vote("llm_predictor", Side.PUT, call.confidence, {"reason": call.reason})
        return Vote("llm_predictor", Side.FLAT, 0.0, {"reason": call.reason or call.error})

    def evaluate(
        self,
        df: pd.DataFrame,
        *,
        df_higher: pd.DataFrame | None = None,
        binary: bool = True,
        asset: str = "",
        payout: float | None = None,
        allow_llm: bool = True,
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
        if self.predictor is not None:
            votes.append(self._vote_trend_predictor(closed, binary, asset))

        # ---- LLM Predictor: shadow = log only, advisor = one weighted vote, primary = the LLM's call IS the call ----
        if self.llm is not None and binary:
            llm_vote = (self._llm_vote(closed, votes, asset, payout) if allow_llm else
                        Vote("llm_predictor", Side.FLAT, 0.0, {"reason": "skipped_market_or_risk"}))
            if self.llm.mode == "primary":
                bar_time = closed.index[-1] if len(closed) else None
                return CouncilResult(side=llm_vote.side, confidence=round(float(llm_vote.confidence), 4), votes=votes + [llm_vote], bar_time=bar_time)
            if self.llm.mode == "advisor":
                votes.append(llm_vote)

        # A trade needs at least one TRIGGER voter (confirm-only voters such as the trend filter
        # cannot trade alone: measured 48.5-49.2% accuracy on 90k real 1m signals, below chance).
        if not any(v.side != Side.FLAT and v.confidence > 0 and v.agent not in self.confirm_only for v in votes):
            return CouncilResult(Side.FLAT, 0.0, votes, closed.index[-1] if len(closed) else None)

        # Accumulate weight and confidence mass per side
        weight_sum: dict[Side, float] = {Side.CALL: 0.0, Side.PUT: 0.0, Side.BUY: 0.0, Side.SELL: 0.0}
        conf_mass: dict[Side, float] = {Side.CALL: 0.0, Side.PUT: 0.0, Side.BUY: 0.0, Side.SELL: 0.0}
        weights = self.weights
        if not binary:
            weights = {k: w for k, w in weights.items() if k not in {"trend_predictor", "llm_predictor"}}
            total = sum(weights.values()) or 1.0
            weights = {k: w / total for k, w in weights.items()}
        for v in votes:
            w = weights.get(v.agent, 0.0)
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
