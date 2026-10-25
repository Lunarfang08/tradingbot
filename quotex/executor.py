"""Place CALL/PUT on Quotex (or dry-run)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class OrderResult:
    ok: bool
    direction: str
    stake: float
    expiry: str
    payout: float | None
    dry_run: bool
    message: str
    entry_price: float | None = None
    result: str | None = None  # win | loss | pending | invalid
    pnl: float = 0.0


class QuotexExecutor:
    def __init__(self, page, cfg: dict[str, Any]):
        self.page = page
        self.cfg = cfg
        self.selectors = cfg.get("selectors", {})
        self.dry_run = bool(cfg.get("dry_run", True))

    def set_stake(self, amount: float) -> None:
        sel = self.selectors.get("amount_input", 'input[type="number"]')
        try:
            loc = self.page.locator(sel)
            if loc.count() == 0:
                logger.warning("Stake input not found")
                return
            loc.first.fill(str(amount))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not set stake: %s", exc)

    def place(
        self,
        direction: str,
        stake: float,
        expiry: str,
        payout: float | None = None,
    ) -> OrderResult:
        direction = direction.upper()
        if direction not in {"CALL", "PUT"}:
            return OrderResult(False, direction, stake, expiry, payout, self.dry_run, "bad_direction")

        if self.dry_run:
            logger.info("DRY-RUN %s stake=%s expiry=%s payout=%s", direction, stake, expiry, payout)
            return OrderResult(
                True,
                direction,
                stake,
                expiry,
                payout,
                True,
                "dry_run",
                result="pending",
            )

        self.set_stake(stake)
        call_sel = self.selectors.get("call_button", "text=Up")
        put_sel = self.selectors.get("put_button", "text=Down")
        btn = call_sel if direction == "CALL" else put_sel
        try:
            self.page.locator(btn).first.click(timeout=10000)
            logger.info("Placed %s stake=%s", direction, stake)
            return OrderResult(True, direction, stake, expiry, payout, False, "submitted", result="pending")
        except Exception as exc:  # noqa: BLE001
            logger.error("Order failed: %s", exc)
            return OrderResult(False, direction, stake, expiry, payout, False, str(exc), result="invalid")

    def wait_settlement(self, expiry: str, order: OrderResult) -> OrderResult:
        """Best-effort wait for binary expiry. Settlement parsing is UI-dependent."""
        minutes = 1
        if expiry.endswith("m"):
            try:
                minutes = int(expiry[:-1])
            except ValueError:
                minutes = 1
        # In dry-run we do not invent win/loss
        if order.dry_run:
            order.result = "invalid"
            order.message = "dry_run_no_settlement"
            return order
        time.sleep(minutes * 60 + 5)
        # Without reliable settlement scrape, mark invalid for manual review
        order.result = "invalid"
        order.message = "settlement_parse_pending_ui_calibration"
        return order
