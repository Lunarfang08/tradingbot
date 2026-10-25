"""Pre-trade risk gates: daily loss, trade count, consecutive losses, emergency stop."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone


@dataclass
class RiskState:
    day: date = field(default_factory=lambda: datetime.now(timezone.utc).date())
    day_start_equity: float = 0.0
    realized_pnl_today: float = 0.0
    trades_today: int = 0
    consecutive_losses: int = 0
    halt_reason: str | None = None


@dataclass
class RiskDecision:
    allowed: bool
    reason: str


class RiskManager:
    def __init__(self, risk_cfg: dict, shared_cfg: dict | None = None):
        self.risk_cfg = risk_cfg or {}
        self.shared_cfg = shared_cfg or {}
        self.state = RiskState()

    def reset_day_if_needed(self, equity: float | None = None) -> None:
        today = datetime.now(timezone.utc).date()
        if self.state.day != today:
            self.state = RiskState(
                day=today,
                day_start_equity=float(equity or self.state.day_start_equity or 0.0),
            )
        elif equity is not None and self.state.day_start_equity <= 0:
            self.state.day_start_equity = float(equity)

    def set_halt(self, reason: str) -> None:
        self.state.halt_reason = reason

    def clear_halt(self) -> None:
        self.state.halt_reason = None

    def allow_trade(
        self,
        *,
        equity: float | None = None,
        payout_percent: float | None = None,
        min_payout_percent: float | None = None,
        martingale_step: int = 0,
    ) -> RiskDecision:
        self.reset_day_if_needed(equity)

        if not self.shared_cfg.get("trading_enabled", False):
            return RiskDecision(False, "trading_disabled")
        if self.shared_cfg.get("emergency_stop", False):
            return RiskDecision(False, "emergency_stop")
        if self.state.halt_reason:
            return RiskDecision(False, self.state.halt_reason)

        daily_trade_limit = int(self.risk_cfg.get("daily_trade_limit", 30))
        if self.state.trades_today >= daily_trade_limit:
            return RiskDecision(False, "daily_trade_limit")

        consec_stop = int(
            self.risk_cfg.get(
                "consecutive_loss_stop",
                self.risk_cfg.get("MaxConsecutiveLosses", 3),
            )
        )
        if self.state.consecutive_losses >= consec_stop:
            self.state.halt_reason = "consecutive_loss_stop"
            return RiskDecision(False, "consecutive_loss_stop")

        # Fixed USD daily loss (Quotex) or percent (others)
        daily_loss_usd = self.risk_cfg.get("daily_loss_limit_usd")
        if daily_loss_usd is not None and self.state.realized_pnl_today <= -abs(float(daily_loss_usd)):
            self.state.halt_reason = "daily_loss_limit"
            return RiskDecision(False, "daily_loss_limit")

        daily_loss_pct = self.risk_cfg.get("daily_loss_limit_percent")
        if daily_loss_pct is not None and self.state.day_start_equity > 0:
            limit = self.state.day_start_equity * (float(daily_loss_pct) / 100.0)
            if self.state.realized_pnl_today <= -limit:
                self.state.halt_reason = "daily_loss_limit"
                return RiskDecision(False, "daily_loss_limit")

        if min_payout_percent is not None and payout_percent is not None:
            if float(payout_percent) < float(min_payout_percent):
                return RiskDecision(False, "payout_filter")

        if self.risk_cfg.get("martingale_enabled", False):
            max_steps = int(self.risk_cfg.get("martingale_max_steps", 3))
            if martingale_step > max_steps:
                return RiskDecision(False, "martingale_max_steps")
        elif martingale_step > 0:
            return RiskDecision(False, "martingale_disabled")

        return RiskDecision(True, "ok")

    def record_result(self, pnl: float) -> None:
        self.state.trades_today += 1
        self.state.realized_pnl_today += float(pnl)
        if pnl < 0:
            self.state.consecutive_losses += 1
        elif pnl > 0:
            self.state.consecutive_losses = 0
