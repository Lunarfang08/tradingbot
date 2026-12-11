"""Agent 3 — RiskWarden: risk limits, cooldowns, candle-edge blocks, careful mode."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from agents.careful_mode import CarefulMode
from agents.types import Side
from shared.risk import RiskManager


@dataclass
class RiskVerdict:
    allowed: bool
    reason: str


class RiskWarden:
    def __init__(self, agents_cfg: dict, shared_cfg: dict, *, dry_run: bool = True):
        risk_cfg = agents_cfg.get("risk", {})
        self.dry_run = dry_run
        self.rm = RiskManager(risk_cfg, shared_cfg)
        self.min_payout = float(risk_cfg.get("min_payout_percent", 80))
        self.max_concurrent = int(agents_cfg.get("max_concurrent_trades", 2))
        self.base_cooldown = float(agents_cfg.get("asset_cooldown_seconds", 120))
        self.cooldown = self.base_cooldown
        self.edge_block = int(agents_cfg.get("candle_edge_block_seconds", 5))
        self.careful = CarefulMode(agents_cfg.get("careful", {}))
        self._last_trade_at: dict[str, float] = {}
        self._open_count = 0

    def set_open_count(self, n: int) -> None:
        self._open_count = n

    def note_trade(self, asset: str) -> None:
        self._last_trade_at[asset] = time.time()

    def record_result(self, pnl: float) -> None:
        """Legacy hook — prefer on_trade_result so careful-mode gets win/loss explicitly."""
        self.on_trade_result(won=pnl > 0, pnl=pnl)

    def on_trade_result(self, *, won: bool, pnl: float) -> dict[str, Any]:
        self.rm.record_result(pnl)
        state = self.careful.on_result(won=won, pnl=pnl)
        self._sync_cooldown()
        return {
            "consecutive_losses": self.rm.state.consecutive_losses,
            "careful": self.careful.snapshot(),
            "won": won,
            "pnl": pnl,
            "state": state,
        }

    def _sync_cooldown(self) -> None:
        self.cooldown = self.base_cooldown * self.careful.cooldown_multiplier()

    def stake_multiplier(self) -> float:
        return self.careful.stake_multiplier()

    def effective_min_confidence(self, base: float) -> float:
        return self.careful.effective_min_confidence(base)

    def _candle_edge_ok(self) -> bool:
        # Block first/last N seconds of each UTC minute (1m candle edges)
        sec = datetime.now(timezone.utc).second
        if sec < self.edge_block or sec >= 60 - self.edge_block:
            return False
        return True

    def allow(
        self,
        asset: str,
        side: Side,
        *,
        payout_percent: float | None = None,
        equity: float | None = None,
    ) -> RiskVerdict:
        if side == Side.FLAT:
            return RiskVerdict(False, "flat")
        pause = self.careful.pause_reason()
        if pause:
            return RiskVerdict(False, pause)
        if not self._candle_edge_ok():
            return RiskVerdict(False, "candle_edge")
        last = self._last_trade_at.get(asset)
        if last and time.time() - last < self.cooldown:
            return RiskVerdict(False, "asset_cooldown")
        if self._open_count >= self.max_concurrent:
            return RiskVerdict(False, "max_concurrent")

        # Dry-run may simulate approvals even when trading_enabled=false,
        # but emergency_stop still hard-blocks.
        shared = dict(self.rm.shared_cfg or {})
        if self.dry_run:
            if shared.get("emergency_stop"):
                return RiskVerdict(False, "emergency_stop")
            shared = {**shared, "trading_enabled": True}
            self.rm.shared_cfg = shared

        enforce = bool((self.rm.risk_cfg or {}).get("enforce_min_payout", True))
        min_p = self.min_payout if (payout_percent is not None or enforce) else None
        # When enforce is on and payout unknown on Quotex-like paths, still pass None
        # (orchestrator hard-blocks live place separately once payout is read).
        if payout_percent is None:
            min_p = None
        d = self.rm.allow_trade(
            equity=equity,
            payout_percent=payout_percent,
            min_payout_percent=min_p,
        )
        return RiskVerdict(d.allowed, d.reason)
