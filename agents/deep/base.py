"""Shared types for the deep-agent desk.

Every analyst returns a Vote per day: direction (+1 long, -1 short, 0 no view) and a
confidence in [0, 1]. Analysts only read data available at or before the decision day.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Vote:
    direction: int  # +1 long, -1 short, 0 no view
    confidence: float  # 0..1, meaningful only when direction != 0
    reason: str = ""

    def __post_init__(self) -> None:
        if self.direction not in (-1, 0, 1):
            raise ValueError(f"direction must be -1, 0 or 1, got {self.direction}")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence must be in [0, 1], got {self.confidence}")


NO_VIEW = Vote(0, 0.0, "no_view")
