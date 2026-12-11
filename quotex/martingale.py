"""Optional martingale recovery (OFF by default; hard-capped)."""

from __future__ import annotations


class Martingale:
    def __init__(self, enabled: bool, max_steps: int = 3, multiplier: float = 2.0, base_stake: float = 2.0):
        self.enabled = enabled
        self.max_steps = max_steps
        self.multiplier = multiplier
        self.base_stake = base_stake
        self.step = 0

    def current_stake(self) -> float:
        if not self.enabled or self.step == 0:
            return self.base_stake
        return round(self.base_stake * (self.multiplier ** self.step), 2)

    def on_result(self, won: bool) -> None:
        if not self.enabled:
            self.step = 0
            return
        if won:
            self.step = 0
        else:
            self.step = min(self.step + 1, self.max_steps)
