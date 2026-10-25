"""Shared dataclasses for Sentinel Desk agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Side(str, Enum):
    FLAT = "FLAT"
    CALL = "CALL"
    PUT = "PUT"
    BUY = "BUY"
    SELL = "SELL"


class Regime(str, Enum):
    TREND = "trend"
    RANGE = "range"
    CHAOS = "chaos"
    UNKNOWN = "unknown"


@dataclass
class Vote:
    agent: str
    side: Side
    confidence: float
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketContext:
    asset: str
    regime: Regime
    session_ok: bool
    atr: float
    atr_percentile: float
    adx: float
    payout_percent: float | None = None
    block: bool = False
    block_reason: str = ""
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass
class CouncilResult:
    side: Side
    confidence: float
    votes: list[Vote]
    bar_time: Any = None


@dataclass
class GateDecision:
    approved: bool
    side: Side
    confidence: float
    reason: str
    votes: list[Vote] = field(default_factory=list)
    regime: Regime = Regime.UNKNOWN
    llm_veto: bool = False
    llm_reason: str = ""
    context: dict[str, Any] = field(default_factory=dict)
