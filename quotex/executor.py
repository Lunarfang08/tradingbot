"""Place CALL/PUT on Quotex (or dry-run)."""

from __future__ import annotations

import logging
import math
import re
import time
import uuid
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
    click_started_at: float | None = None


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
            "input.input-control__input",  # current Quotex layout: value shows like "300 $"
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
            if re.fullmatch(r"\d+([.,]\d+)?", val.replace("$", "").replace(" ", "")) or val == "":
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
        """Set and verify stake (3 attempts: the Quotex panel re-renders right after chart switches)."""
        for attempt in range(3):
            if self._set_stake_once(amount):
                return True
            logger.warning("Stake attempt %d/3 failed; retrying", attempt + 1)
            try:
                self.page.wait_for_timeout(800)
            except Exception:  # noqa: BLE001
                pass
        return False

    def _set_stake_once(self, amount: float, *, verify_only: bool = False) -> bool:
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
                    cur = self._read_stake_value(el)
                    if cur is not None and abs(cur - target) <= 0.001:
                        logger.info("Stake already %s - not retyping", target)
                        return True
                    if verify_only:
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
                        logger.warning("stake fill attempt failed sel=%s: %s", sel, str(exc).splitlines()[0][:160])
            except Exception as exc:  # noqa: BLE001
                logger.debug("amount selector %s: %s", sel, exc)
        logger.warning("Stake input not found or not verified for amount=%s", amount)
        return False

    def _read_entry_price(self, asset: str | None = None) -> float | None:
        # Prefer the live WebSocket tick (the chart price is a canvas and not readable from the DOM).
        if self.feed is not None and asset and hasattr(self.feed, "last_price"):
            try:
                px = self.feed.last_price(asset, max_age_s=90.0)  # OTC feeds can pause 30-60 s; a longer stall still refuses (dead feed)
                if px is not None:
                    return px
            except Exception as exc:  # noqa: BLE001
                logger.debug("entry price via ws tick: %s", exc)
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

    def _trades_badge(self) -> int | None:
        """Number on the 'Trades N' tab (open trades). Authoritative proof an order was accepted."""
        try:
            v = self.page.evaluate(
                """() => {
                  for (const el of document.querySelectorAll('div,span,button')) {
                    const t = (el.innerText || '').trim();
                    const m = t.match(/^Trades\\s*\\n?\\s*(\\d+)$/i);
                    if (m) { const r = el.getBoundingClientRect(); if (r.width > 0) return parseInt(m[1], 10); }
                  }
                  return null;
                }"""
            )
            return int(v) if v is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _chart_unavailable(self) -> bool:
        try:
            return bool(
                self.page.evaluate(
                    "() => /chart is not\\s+available|cannot show the chart/i.test(document.body.innerText || '')"
                )
            )
        except Exception:  # noqa: BLE001
            return False

    def _confirm_click(self, before_fp: str, before_count: int | None = None) -> bool:
        if before_count is not None:
            # Strict: the open-trades counter must go up (no soft "assume it worked").
            for _ in range(8):
                self.page.wait_for_timeout(500)
                now = self._trades_badge()
                if now is not None and now > before_count:
                    return True
            return False
        # Without the open-deal counter, a closed-history change cannot prove entry.
        return False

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

        if not self.dry_run:
            from quotex.browser_session import QuotexSession
            from types import SimpleNamespace
            if QuotexSession.is_live_account_ui(SimpleNamespace(page=self.page)):
                return OrderResult(False, direction, stake, expiry, payout, False, "demo_account_unverified", result="invalid")

        # Prepare UI before click when live
        if not self.dry_run and self.market_data is not None:
            if asset:
                try:
                    self.market_data.select_asset(asset)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("select_asset before place: %s", exc)
            try:
                expiry_ok = bool(self.market_data.set_expiry(expiry))
            except Exception as exc:  # noqa: BLE001
                logger.warning("set_expiry before place: %s", exc)
                expiry_ok = False
            if not expiry_ok:
                # Wrong expiry would silently corrupt accuracy stats: refuse instead.
                logger.error("Refusing live place: trade timer does not show %s", expiry)
                return OrderResult(
                    False, direction, stake, expiry, payout, False, "expiry_unverified", result="invalid"
                )

        if not self.dry_run and self.market_data is not None:
            min_p = float((self.cfg.get("payout_filter") or {}).get("min_payout_percent", 80))
            try:
                live_p = self.market_data.read_payout_percent()
            except Exception:  # noqa: BLE001
                live_p = None
            if live_p is None or live_p < min_p:
                logger.error("Refusing live place: payout %s%% below minimum %s%% on the open chart", live_p, min_p)
                return OrderResult(False, direction, stake, expiry, live_p, False, "payout_below_min", result="invalid")
            payout = live_p

        entry_price = self._read_entry_price(asset)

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

        entry_price = self._read_entry_price(asset)
        if entry_price is None or not math.isfinite(entry_price) or entry_price <= 0:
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

        click_start = None
        try:
            if self._chart_unavailable():
                raise RuntimeError("Quotex chart unavailable for this pair - skipping order")
            before_fp = self._history_fingerprint()
            before_count = self._trades_badge()
            if QuotexSession.is_live_account_ui(SimpleNamespace(page=self.page)):
                raise RuntimeError("Demo account verification failed before click")
            def verify_order():
                nonlocal click_start, before_count, payout
                if QuotexSession.is_live_account_ui(SimpleNamespace(page=self.page)):
                    raise RuntimeError("Demo account verification failed before click")
                if self.market_data is not None:
                    if (asset and not self._assert_active_asset(asset)) or not self.market_data.set_expiry(expiry):
                        raise RuntimeError("Chart or expiry changed before click")
                    current_payout = self.market_data.read_payout_percent()
                    if current_payout is None or not math.isfinite(current_payout) or current_payout < min_p:
                        raise RuntimeError("Payout changed before click")
                    payout = current_payout
                if not self._set_stake_once(stake, verify_only=True):
                    raise RuntimeError("Stake changed before click")
                before_count = self._trades_badge()
                click_start = time.time()

            clicked = self._click_deal_button(direction, verify_order)
            if not clicked:
                raise RuntimeError(f"Could not find deal-panel {direction} button")
            confirmed = self._confirm_click(before_fp, before_count)
            from quotex.feed import QuotexFeed
            receipt = (self.feed.find_open_receipt(asset, direction, stake, expiry, click_start)
                       if click_start is not None and isinstance(self.feed, QuotexFeed) else None)
            if receipt is None and not confirmed:
                raise RuntimeError("submission_uncertain")
            trade_id = str(receipt["id"]) if receipt else f"local-qx-{uuid.uuid4().hex}"
            if receipt:
                entry_price = float(receipt["openPrice"])
            self._recover_trade_page()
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
            logger.error("Order failed: %s (asset=%s side=%s)", exc, asset, direction)
            self._recover_trade_page()
            return OrderResult(
                False, direction, stake, expiry, payout, False, str(exc), result="invalid", entry_price=entry_price,
                click_started_at=click_start if str(exc) == "submission_uncertain" else None,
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

    def _click_deal_button(self, direction: str, verify_order) -> bool:
        """Resolve one deal-panel button, test actionability, then dispatch at most one click."""
        label = "Buy" if direction == "CALL" else "Sell"
        buttons = self.page.get_by_role("button", name=label, exact=True)
        reason = "deal_panel_missing"
        visibility = "unknown"
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                visibility = self.page.evaluate("() => document.visibilityState")
                matches = []
                for button in buttons.all():
                    if not button.is_visible():
                        continue
                    handle = button.element_handle(timeout=350)
                    in_panel = handle.evaluate("""(el) => {
                        for (let panel = el.parentElement, i = 0; panel && i < 6; panel = panel.parentElement, i++) {
                            if (panel === document.body || panel.getBoundingClientRect().width > innerWidth * .7) break;
                            const names = [...panel.querySelectorAll('button,[role=button]')]
                                .map(b => (b.innerText || b.getAttribute('aria-label') || '').trim());
                            if (names.includes('Buy') && names.includes('Sell') &&
                                /investment|stake/i.test(panel.innerText) && /time|expiry/i.test(panel.innerText)) return true;
                        }
                        return false;
                    }""")
                    if in_panel:
                        matches.append(handle)
                if len(matches) == 1:
                    button = matches[0]
                    reason = "button_not_actionable"
                    button.click(trial=True, timeout=350)
                    break
                reason = "ambiguous_buttons" if len(matches) > 1 else "deal_panel_missing"
                self.page.wait_for_timeout(150)
            except Exception as exc:
                reason = f"preclick_{type(exc).__name__}"
        else:
            logger.warning("Deal button unavailable side=%s visibility=%s reason=%s", direction, visibility, reason)
            return False

        verify_order()
        try:
            button.click(timeout=1500)
        except Exception as exc:
            # Once dispatch starts, only a receipt or reconciliation may resolve the outcome.
            raise RuntimeError("submission_uncertain") from exc
        logger.info("Deal button clicked side=%s visibility=%s", direction, visibility)
        return True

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
