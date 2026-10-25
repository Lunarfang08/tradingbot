"""Careful trading after mistakes — raise bar, cut stake, pause briefly."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any


@dataclass
class CarefulState:
    consecutive_losses: int = 0
    consecutive_wins: int = 0
    conf_boost: float = 0.0
    stake_mult: float = 1.0
    cooldown_mult: float = 1.0
    pause_until: float = 0.0
    last_result: str = ""


class CarefulMode:
    """
    After a loss: trade smaller, demand higher confidence, wait longer.
    After wins: ease back gradually (not instantly).
    """

    def __init__(self, cfg: dict[str, Any] | None = None):
        c = cfg or {}
        self.enabled = bool(c.get("enabled", True))
        self.conf_boost_per_loss = float(c.get("conf_boost_per_loss", 0.05))
        self.max_conf_boost = float(c.get("max_conf_boost", 0.25))
        self.stake_cut_per_loss = float(c.get("stake_cut_per_loss", 0.35))
        self.min_stake_mult = float(c.get("min_stake_mult", 0.25))
        self.cooldown_mult_per_loss = float(c.get("cooldown_mult_per_loss", 1.0))
        self.pause_seconds_after_loss = float(c.get("pause_seconds_after_loss", 60))
        self.wins_to_ease = int(c.get("wins_to_ease", 2))
        self.ease_conf_step = float(c.get("ease_conf_step", 0.02))
        self.ease_stake_step = float(c.get("ease_stake_step", 0.25))
        self.state = CarefulState()

    def on_result(self, *, won: bool, pnl: float = 0.0) -> CarefulState:
        if not self.enabled:
            return self.state
        if won or pnl > 0:
            self.state.consecutive_losses = 0
            self.state.consecutive_wins += 1
            self.state.last_result = "win"
            if self.state.consecutive_wins >= self.wins_to_ease:
                self.state.conf_boost = max(0.0, self.state.conf_boost - self.ease_conf_step)
                self.state.stake_mult = min(1.0, self.state.stake_mult + self.ease_stake_step)
                self.state.cooldown_mult = max(1.0, self.state.cooldown_mult - 0.5)
                if self.state.conf_boost <= 0 and self.state.stake_mult >= 1.0:
                    self.state.cooldown_mult = 1.0
                    self.state.consecutive_wins = 0
        else:
            self.state.consecutive_wins = 0
            self.state.consecutive_losses += 1
            self.state.last_result = "loss"
            n = self.state.consecutive_losses
            self.state.conf_boost = min(self.max_conf_boost, n * self.conf_boost_per_loss)
            self.state.stake_mult = max(self.min_stake_mult, 1.0 - n * self.stake_cut_per_loss)
            self.state.cooldown_mult = 1.0 + n * self.cooldown_mult_per_loss
            if self.pause_seconds_after_loss > 0:
                self.state.pause_until = time.time() + self.pause_seconds_after_loss
        return self.state

    def effective_min_confidence(self, base: float) -> float:
        return min(0.95, float(base) + (self.state.conf_boost if self.enabled else 0.0))

    def stake_multiplier(self) -> float:
        return self.state.stake_mult if self.enabled else 1.0

    def cooldown_multiplier(self) -> float:
        return self.state.cooldown_mult if self.enabled else 1.0

    def pause_reason(self) -> str | None:
        if not self.enabled:
            return None
        if time.time() < self.state.pause_until:
            return "careful_pause_after_loss"
        return None

    def snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "consecutive_losses": self.state.consecutive_losses,
            "consecutive_wins": self.state.consecutive_wins,
            "conf_boost": round(self.state.conf_boost, 4),
            "stake_mult": round(self.state.stake_mult, 4),
            "cooldown_mult": round(self.state.cooldown_mult, 4),
            "paused": bool(self.pause_reason()),
            "last_result": self.state.last_result,
        }
