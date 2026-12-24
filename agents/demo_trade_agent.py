"""Review demo entries and learn from the ledger without changing order sizes."""

from __future__ import annotations

import math
import os
from collections import deque
from datetime import datetime, timedelta, timezone

from agents.llm_oracle import LLMOracle
from agents.types import GateDecision, Side
from shared.ledger import Ledger


class DemoTradeAgent:
    def __init__(self, platform: str, cfg: dict, llm_cfg: dict, ledger: Ledger, *, cost_rate: float):
        self.platform = platform
        self.cfg = cfg
        self.min_profit_probability = float(cfg.get("min_profit_probability", 0))
        if not 0 <= self.min_profit_probability <= 1:
            raise ValueError("min_profit_probability must be between 0 and 1")
        self.entry_mode = cfg.get("entry_mode", {}).get(platform, "price_move")
        if self.entry_mode not in {"price_move", "reversal"}:
            raise ValueError(f"Invalid demo entry mode for {platform}: {self.entry_mode}")
        self.ledger = ledger
        self.cost_rate = cost_rate
        self.oracle = LLMOracle({**llm_cfg, "timeout_seconds": cfg["review_timeout_seconds"]})
        self.signals = {}
        self.thresholds = {}
        self.prices: dict[str, deque] = {}

    def observe(self, asset: str, now: float, price: float, source: str) -> float | None:
        samples = self.prices.setdefault(asset, deque(maxlen=300))
        if samples and (now - samples[-1][0] > 15 or source != samples[-1][2]):
            samples.clear()
            self.signals.pop(asset, None)
        samples.append((now, price, source))
        lookback = self.cfg["lookback_seconds"]
        while len(samples) > 1 and samples[1][0] <= now - lookback:
            samples.popleft()
        start, anchor, _ = samples[0]
        if now - start < lookback:
            return None
        return 10_000 * (price / anchor - 1)

    def review_available(self) -> bool:
        key = {"openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY", "openrouter": "OPENROUTER_API_KEY"}.get(
            self.oracle.provider
        )
        return bool(self.oracle.enabled and key and os.getenv(key))

    def min_move_bps(self, asset: str) -> float:
        return self.cfg.get("min_move_bps_by_asset", {}).get(asset, self.cfg["min_move_bps"][self.platform])

    def assess(self, asset: str, side: Side, context: dict, *, now: datetime | None = None, setup=None) -> tuple[GateDecision, int | None]:
        now = now or datetime.now(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        state = self.ledger.demo_agent_state(
            self.platform, asset, side.value, midnight.isoformat(),
            (now - timedelta(seconds=self.cfg["review_spacing_seconds"])).isoformat(), self.cost_rate,
            profit_since=(now - timedelta(days=30)).isoformat() if self.min_profit_probability else None,
        )
        expected = self.cfg["target_entries"] * (now - midnight).total_seconds() / 86_400
        behind = state["entries"] < int(expected)
        outcomes = state["outcomes"]
        # Shrink small samples toward neutral. Only raise this setup's threshold, with a hard bound.
        losses = sum(row["pnl"] - (0 if row["fees_complete"] else row["stake"] * self.cost_rate) <= 0 for row in outcomes)
        penalty = min(0.5, max(0.0, 2 * (losses + 4) / (len(outcomes) + 8) - 1))
        threshold = self.min_move_bps(asset) * (1 + penalty)
        self.thresholds[asset, side.value] = threshold
        context.update({"strategy": "demo_agent", "entries_today": state["entries"], "target_entries": self.cfg["target_entries"],
                        "reviews_today": state["reviews"], "behind_target": behind, "threshold_bps": round(threshold, 3),
                        "learned_samples": len(outcomes), "learned_losses_after_costs": losses})
        decision = GateDecision(False, side, 0.0, "agent_entry", context=context)
        daily_loss_limit = float(self.cfg.get("daily_loss_limit_usd") or 0)
        if daily_loss_limit > 0 and state["pnl"] <= -daily_loss_limit:
            decision.reason = "daily_loss_limit"
        elif context["move_bps"] is None:
            decision.reason = "waiting_price_window"
        elif (context.get("setup_move_bps", context["move_bps"]) * (1 if side == Side.PUT else -1)) < threshold:
            decision.reason = "below_move_threshold"
        elif self.min_profit_probability and not self._profit_supported(state["profit_outcomes"], context):
            decision.reason = "below_profit_probability"
        elif setup is None and any(row["asset"] == asset and row["side"] == side.value and row["llm_veto"]
                 for row in state["recent_reviews"]):
            decision.reason = "llm_veto_cooldown"
        else:
            decision.approved = True
        if not decision.approved:
            return decision, None

        if setup and setup.review:
            verdict, confidence, reason, *tag = setup.review
            context["review"] = verdict
            context["review_reused"] = True
            if tag:
                context["llm_regime"] = tag[0]
            decision.llm_reason = reason
            decision.confidence = confidence
            if verdict == "veto":
                decision.approved, decision.llm_veto, decision.reason = False, True, "llm_veto"
            return decision, None

        if state["reviews"] >= self.cfg["review_limit"]:
            context["review"] = "budget_exhausted"
            return decision, None
        if state["recent_reviews"] or not self.review_available():
            context["review"] = "cooldown" if state["recent_reviews"] else "unavailable"
            return decision, None

        ts = now.isoformat()
        decision_id = self.ledger.record_decision(platform=self.platform, asset=asset, ts=ts, bar_time=ts,
            side=side.value, gate_action="pending", gate_reason="reviewing", llm_reason="demo_review:requested", context=context)
        context["recent_same_direction"] = state["recent_entries"]
        context["rationale"] = ("Mean reversion after a completed reversal candle" if context.get("reversal_confirmed")
                                else "Mean reversion on a price excursion; reversal is unconfirmed")
        context["estimated_round_trip_cost_bps"] = self.cost_rate * 10000
        evidence = {k: v for k, v in context.items()
                    if k not in {"behind_target", "target_entries", "entries_today", "reviews_today"}}
        review = self.oracle.review_setup(asset, side, evidence, setup.key if setup else ts)
        if self.oracle.cfg.get("tag_regime") and getattr(review, "regime_tag", None):
            context["llm_regime"] = review.regime_tag
        decision.llm_reason = f"demo_review:{review.reason}"
        decision.confidence = review.confidence
        would_veto = not review.abstained and review.veto and review.confidence >= 0.8
        advisory = asset in self.cfg.get("advisory_review_assets", [])
        decision.llm_veto = would_veto and not advisory
        if review.abstained:
            context["review"] = "abstained"
        elif would_veto:
            context["review"] = "advisory_veto" if advisory else "veto"
        else:
            context["review"] = "accepted"
        context["reviews_today"] += 1
        if decision.llm_veto:
            decision.approved = False
            decision.reason = "llm_veto"
        if setup:
            setup.review = (context["review"], decision.confidence, decision.llm_reason)
            if context.get("llm_regime"):
                setup.review += (context["llm_regime"],)
        self.ledger.finish_demo_review(decision_id, decision)
        return decision, decision_id

    def _profit_supported(self, outcomes: list[float], context: dict) -> bool:
        samples = len(outcomes)
        context.update(profit_samples=samples, min_profit_probability=self.min_profit_probability)
        if samples < 20:
            return False
        rate = sum(pnl > 0 for pnl in outcomes) / samples
        # One-sided 95% Wilson lower bound on historical positive-net outcomes.
        z = 1.645
        adjustment = z * z / samples
        lower = (rate + adjustment / 2 - z * math.sqrt((rate * (1 - rate) + adjustment / 4) / samples)) / (1 + adjustment)
        context["profit_rate_lower_bound"] = lower
        return lower >= self.min_profit_probability and sum(outcomes) > 0
