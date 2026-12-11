"""ConfidenceGate — trade only when council + risk + regime + no LLM veto agree."""

from __future__ import annotations

import math

from agents.types import CouncilResult, GateDecision, MarketContext, Side
from agents.risk_warden import RiskWarden


class ConfidenceGate:
    def __init__(self, min_confidence: float = 0.80):
        self.min_confidence = float(min_confidence)

    def decide(
        self,
        market: MarketContext,
        council: CouncilResult,
        risk: RiskWarden,
        *,
        llm_veto: bool = False,
        llm_reason: str = "",
        equity: float | None = None,
    ) -> GateDecision:
        votes = council.votes
        if not math.isfinite(council.confidence) or not 0 <= council.confidence <= 1:
            return GateDecision(False, Side.FLAT, 0.0, "invalid_confidence", votes=votes)
        if market.block:
            return GateDecision(
                False,
                Side.FLAT,
                council.confidence,
                f"market_block:{market.block_reason}",
                votes=votes,
                regime=market.regime,
                llm_veto=llm_veto,
                llm_reason=llm_reason,
                context={"regime": market.regime.value},
            )
        if council.side == Side.FLAT or council.confidence < self.min_confidence:
            return GateDecision(
                False,
                Side.FLAT,
                council.confidence,
                "below_min_confidence" if council.side != Side.FLAT else "no_setup",
                votes=votes,
                regime=market.regime,
                llm_veto=llm_veto,
                llm_reason=llm_reason,
            )
        if llm_veto:
            return GateDecision(
                False,
                council.side,
                council.confidence,
                f"llm_veto:{llm_reason}",
                votes=votes,
                regime=market.regime,
                llm_veto=True,
                llm_reason=llm_reason,
            )
        verdict = risk.allow(
            market.asset,
            council.side,
            payout_percent=market.payout_percent,
            equity=equity,
        )
        if not verdict.allowed:
            return GateDecision(
                False,
                council.side,
                council.confidence,
                f"risk:{verdict.reason}",
                votes=votes,
                regime=market.regime,
                llm_veto=llm_veto,
                llm_reason=llm_reason,
            )
        return GateDecision(
            True,
            council.side,
            council.confidence,
            "approved",
            votes=votes,
            regime=market.regime,
            llm_veto=False,
            llm_reason=llm_reason,
            context={
                "regime": market.regime.value,
                "atr": market.atr,
                "adx": market.adx,
                "payout": market.payout_percent,
            },
        )
