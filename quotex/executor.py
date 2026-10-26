"""Place CALL/PUT on Quotex (or dry-run)."""

from __future__ import annotations

import logging
import re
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
    trade_id: str | None = None


class QuotexExecutor:
    def __init__(self, page, cfg: dict[str, Any], market_data=None, feed=None):
        self.page = page
        self.cfg = cfg
        self.selectors = cfg.get("selectors", {})
        self.dry_run = bool(cfg.get("dry_run", True))
        self.market_data = market_data
        self.feed = feed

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

    def _read_entry_price(self) -> float | None:
        if self.market_data is not None:
            try:
                return self.market_data.read_current_price()
            except Exception as exc:  # noqa: BLE001
                logger.debug("entry price via market_data: %s", exc)
        if self.feed is not None:
            try:
                return self.feed._scrape_last_price()
            except Exception as exc:  # noqa: BLE001
                logger.debug("entry price via feed: %s", exc)
        return None

    def place(
        self,
        direction: str,
        stake: float,
        expiry: str,
        payout: float | None = None,
        *,
        asset: str | None = None,
    ) -> OrderResult:
        direction = direction.upper()
        if direction not in {"CALL", "PUT"}:
            return OrderResult(False, direction, stake, expiry, payout, self.dry_run, "bad_direction")

        # Prepare UI before click when live
        if not self.dry_run and self.market_data is not None:
            if asset:
                try:
                    self.market_data.select_asset(asset)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("select_asset before place: %s", exc)
            try:
                self.market_data.set_expiry(expiry)
            except Exception as exc:  # noqa: BLE001
                logger.warning("set_expiry before place: %s", exc)

        entry_price = self._read_entry_price()

        if self.dry_run:
            logger.info(
                "DRY-RUN %s stake=%s expiry=%s payout=%s entry=%s",
                direction,
                stake,
                expiry,
                payout,
                entry_price,
            )
            return OrderResult(
                True,
                direction,
                stake,
                expiry,
                payout,
                True,
                "dry_run",
                entry_price=entry_price,
                result="pending",
            )

        self.set_stake(stake)
        try:
            clicked = self._click_deal_button(direction)
            if not clicked:
                raise RuntimeError(f"Could not find deal-panel {direction} button")
            # Quotex sometimes redirects to Tournaments after a click — pull back
            self._recover_trade_page()
            if entry_price is None:
                entry_price = self._read_entry_price()
            trade_id = f"qx-{direction}-{int(time.time())}"
            logger.info("Placed %s stake=%s entry=%s", direction, stake, entry_price)
            return OrderResult(
                True,
                direction,
                stake,
                expiry,
                payout,
                False,
                "submitted",
                entry_price=entry_price,
                result="pending",
                trade_id=trade_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Order failed: %s", exc)
            self._recover_trade_page()
            return OrderResult(
                False, direction, stake, expiry, payout, False, str(exc), result="invalid", entry_price=entry_price
            )

    def _recover_trade_page(self) -> None:
        try:
            url = (self.page.url or "").lower()
        except Exception:  # noqa: BLE001
            return
        if "tournament" in url or (
            "trade" not in url and "demo-trade" not in url and "cabinet" not in url
        ):
            logger.warning("Post-order page is %s — returning to demo-trade", url)
            try:
                self.page.goto("https://quotex.com/en/demo-trade", wait_until="domcontentloaded")
                self.page.wait_for_timeout(1000)
            except Exception as exc:  # noqa: BLE001
                logger.warning("demo-trade recovery failed: %s", exc)

    def _click_deal_button(self, direction: str) -> bool:
        """Click Buy/Sell only in the deal panel — avoid sidebar / Tournaments links."""
        label = "Buy" if direction == "CALL" else "Sell"
        # Prefer scoped selectors (deal/section), then configured, then role=button
        candidates = [
            self.selectors.get("call_button" if direction == "CALL" else "put_button", ""),
            f'.section-deal button:has-text("{label}")',
            f'[class*="section-deal"] button:has-text("{label}")',
            (
                '[class*="call"]:has-text("Buy"), button[class*="green"]:has-text("Buy")'
                if direction == "CALL"
                else '[class*="put"]:has-text("Sell"), button[class*="red"]:has-text("Sell")'
            ),
            f'button:has-text("{label}")',
        ]

        for sel in candidates:
            if not sel:
                continue
            try:
                loc = self.page.locator(sel)
                n = min(loc.count(), 6)
                for i in range(n):
                    el = loc.nth(i)
                    if not el.is_visible(timeout=400):
                        continue
                    # Skip tiny sidebar icons / links that aren't the big deal button
                    try:
                        box = el.bounding_box()
                        if box and (box["width"] < 40 or box["height"] < 24):
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                    el.click(timeout=5000, force=False)
                    self.page.wait_for_timeout(400)
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def wait_settlement(self, expiry: str, order: OrderResult, *, asset: str | None = None) -> OrderResult:
        """Wait for binary expiry; settle via WS feed events, then UI history scrape."""
        minutes = 1
        if expiry.endswith("m"):
            try:
                minutes = int(expiry[:-1])
            except ValueError:
                minutes = 1
        if order.dry_run:
            order.result = "invalid"
            order.message = "dry_run_no_settlement"
            return order

        wait_s = minutes * 60 + 8
        logger.info("Waiting %ss for settlement…", wait_s)
        deadline = time.time() + wait_s
        matched = None
        while time.time() < deadline:
            if self.feed is not None:
                for evt in self.feed.pop_settlements():
                    if asset and evt.asset not in {asset, asset.replace("/", "")}:
                        # keep unmatched for watcher; stash via re-queue not available — skip filter loosely
                        if evt.asset != "UNKNOWN" and normalize_loose(asset) != normalize_loose(evt.asset):
                            continue
                    if evt.result in {"win", "loss"}:
                        matched = evt
                        break
            if matched:
                break
            time.sleep(2)

        if matched is None and self.feed is not None:
            # UI history fallback after expiry
            for evt in self.feed.scrape_deals_history():
                if evt.result not in {"win", "loss"}:
                    continue
                if asset and evt.asset not in {"UNKNOWN", normalize_loose(asset)}:
                    if normalize_loose(evt.asset) != normalize_loose(asset):
                        continue
                matched = evt
                break

        if matched is None:
            # Last resort: infer from entry vs current price if we have both
            exit_price = self._read_entry_price()
            if order.entry_price is not None and exit_price is not None:
                if order.direction == "CALL":
                    won = exit_price >= order.entry_price
                else:
                    won = exit_price <= order.entry_price
                payout = float(order.payout or 80) / 100.0
                order.result = "win" if won else "loss"
                order.pnl = order.stake * payout if won else -order.stake
                order.message = "settled_via_price_compare"
                return order
            order.result = "invalid"
            order.message = "settlement_unavailable"
            return order

        order.result = matched.result
        order.pnl = float(matched.pnl)
        if order.pnl == 0 and matched.result in {"win", "loss"}:
            payout = float(order.payout or 80) / 100.0
            order.pnl = order.stake * payout if matched.result == "win" else -order.stake
        order.trade_id = matched.trade_id or order.trade_id
        order.message = "settled"
        return order


def normalize_loose(asset: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(asset).upper())
