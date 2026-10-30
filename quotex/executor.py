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

    def _amount_selectors(self) -> list[str]:
        raw = self.selectors.get("amount_input") or ""
        parts = [p.strip() for p in str(raw).split(",") if p.strip()]
        extras = [
            ".section-deal__investment input",
            '[class*="section-deal"] [class*="investment"] input',
            '[class*="investment"] input',
            'input[inputmode="decimal"]',
            'input[inputmode="numeric"]',
            'input[type="number"]',
        ]
        seen: set[str] = set()
        out: list[str] = []
        for sel in parts + extras:
            if sel not in seen:
                seen.add(sel)
                out.append(sel)
        return out

    def _looks_like_stake_input(self, cand) -> bool:
        """Prefer investment/amount fields; skip expiry timers."""
        try:
            val = (cand.input_value(timeout=300) or "").strip()
            ph = (cand.get_attribute("placeholder") or "").strip().lower()
            cls = (cand.get_attribute("class") or "").lower()
            name = (cand.get_attribute("name") or "").lower()
            aria = (cand.get_attribute("aria-label") or "").lower()
            if re.search(r"\d{2}:\d{2}", val) or re.search(r"\d{2}:\d{2}", ph):
                return False
            if "time" in cls or "expiration" in cls or "expir" in name:
                return False
            if any(k in cls or k in name or k in aria or k in ph for k in ("invest", "amount", "stake", "sum")):
                return True
            # Numeric box inside deal panel without time pattern
            if re.fullmatch(r"\d+([.,]\d+)?", val.replace(" ", "")) or val == "":
                return True
        except Exception:  # noqa: BLE001
            return False
        return False

    def _read_stake_value(self, loc) -> float | None:
        try:
            raw = (loc.input_value(timeout=500) or "").strip()
            raw = raw.replace("$", "").replace(" ", "").replace(",", ".")
            m = re.search(r"(\d+(?:\.\d+)?)", raw)
            if not m:
                return None
            return float(m.group(1))
        except Exception:  # noqa: BLE001
            return None

    def set_stake(self, amount: float) -> bool:
        """Set and verify stake. Returns True only when UI value matches amount."""
        target = float(amount)
        for sel in self._amount_selectors():
            try:
                loc = self.page.locator(sel)
                n = min(loc.count(), 8)
                for i in range(n):
                    el = loc.nth(i)
                    try:
                        if not el.is_visible(timeout=400):
                            continue
                    except Exception:  # noqa: BLE001
                        continue
                    if not self._looks_like_stake_input(el):
                        continue
                    try:
                        el.click(timeout=1500)
                        el.fill("")
                        el.fill(str(target))
                        self.page.wait_for_timeout(150)
                        # Some Quotex builds need key events
                        try:
                            el.press("Tab")
                        except Exception:  # noqa: BLE001
                            pass
                        self.page.wait_for_timeout(100)
                        got = self._read_stake_value(el)
                        if got is not None and abs(got - target) <= max(0.01, target * 0.02):
                            logger.info("Stake verified: UI=%s wanted=%s", got, target)
                            return True
                        # retry once with type
                        el.fill("")
                        el.type(str(target), delay=30)
                        self.page.wait_for_timeout(150)
                        got = self._read_stake_value(el)
                        if got is not None and abs(got - target) <= max(0.01, target * 0.02):
                            logger.info("Stake verified (typed): UI=%s wanted=%s", got, target)
                            return True
                        logger.warning("Stake mismatch after fill: UI=%s wanted=%s sel=%s", got, target, sel)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("stake fill attempt failed sel=%s: %s", sel, exc)
            except Exception as exc:  # noqa: BLE001
                logger.debug("amount selector %s: %s", sel, exc)
        logger.warning("Stake input not found or not verified for amount=%s", amount)
        return False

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

    def _assert_active_asset(self, asset: str) -> bool:
        if self.market_data is None:
            return True
        want = re.sub(r"[^A-Z0-9]", "", str(asset).upper())
        try:
            active = self.market_data.detect_active_asset()
        except Exception as exc:  # noqa: BLE001
            logger.warning("detect_active_asset failed: %s", exc)
            return False
        if not active:
            logger.warning("Could not detect active chart asset (wanted %s)", want)
            return False
        got = re.sub(r"[^A-Z0-9]", "", str(active).upper())
        if got != want:
            logger.warning("Active asset mismatch: chart=%s wanted=%s", got, want)
            return False
        return True

    def _history_fingerprint(self) -> str:
        try:
            return str(
                self.page.evaluate(
                    """() => {
                      const rows = document.querySelectorAll(
                        ".deals-list__item, .history-item, [class*='deal'], [class*='history-row']"
                      );
                      const texts = [];
                      for (let i = 0; i < Math.min(rows.length, 5); i++) {
                        texts.push((rows[i].innerText || '').slice(0, 80));
                      }
                      return texts.join('|');
                    }"""
                )
                or ""
            )
        except Exception:  # noqa: BLE001
            return ""

    def _confirm_click(self, before_fp: str) -> bool:
        self.page.wait_for_timeout(600)
        after = self._history_fingerprint()
        if after and after != before_fp:
            return True
        # UI might show an open deal / timer instead of history change
        try:
            openish = self.page.locator(
                "[class*='opened'], [class*='in-progress'], [class*='deal-pending'], "
                "text=/\\d{2}:\\d{2}/"
            )
            if openish.count() > 0:
                return True
        except Exception:  # noqa: BLE001
            pass
        # Soft confirm: assume click landed if no obvious error toast
        try:
            err = self.page.locator("text=/error|failed|insufficient/i")
            if err.count() > 0 and err.first.is_visible(timeout=200):
                return False
        except Exception:  # noqa: BLE001
            pass
        return True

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

        if asset and not self._assert_active_asset(asset):
            return OrderResult(
                False,
                direction,
                stake,
                expiry,
                payout,
                False,
                "asset_mismatch",
                result="invalid",
                entry_price=entry_price,
            )

        entry_price = self._read_entry_price()
        if entry_price is None:
            logger.error("Refusing live place: entry price missing")
            return OrderResult(
                False,
                direction,
                stake,
                expiry,
                payout,
                False,
                "entry_missing",
                result="invalid",
                entry_price=None,
            )

        if not self.set_stake(stake):
            logger.error("Refusing live place: stake not set/verified")
            return OrderResult(
                False,
                direction,
                stake,
                expiry,
                payout,
                False,
                "stake_unverified",
                result="invalid",
                entry_price=entry_price,
            )

        try:
            before_fp = self._history_fingerprint()
            clicked = self._click_deal_button(direction)
            if not clicked:
                raise RuntimeError(f"Could not find deal-panel {direction} button")
            if not self._confirm_click(before_fp):
                raise RuntimeError("Click not confirmed (no UI / history change)")
            # Quotex sometimes redirects to Tournaments after a click — pull back
            self._recover_trade_page()
            trade_id = f"qx-{direction}-{int(time.time())}"
            logger.info("Placed %s stake=%s entry=%s asset=%s", direction, stake, entry_price, asset)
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
            order.result = "pending"
            order.message = "settlement_pending_history"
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
