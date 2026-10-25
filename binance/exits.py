"""Stop-loss / take-profit helpers for Spot."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ExitLevels:
    stop: float
    take: float


def levels_for_long(entry: float, cfg: dict) -> ExitLevels:
    exits = cfg.get("exits", {})
    sl_pct = float(exits.get("stop_loss_percent", 2.0)) / 100.0
    tp_pct = float(exits.get("take_profit_percent", 4.0)) / 100.0
    return ExitLevels(stop=entry * (1 - sl_pct), take=entry * (1 + tp_pct))
