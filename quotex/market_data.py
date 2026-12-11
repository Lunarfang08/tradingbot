"""Market data helpers for Quotex.

Primary path for live trading: read payout from the Quotex UI and use OHLCV
provided by a candle source (chart scrape adapter or offline CSV for backtests).

Quotex does not expose an official candle API. For Stage A backtests we replay
CSV OHLCV. For live, the bot can ingest candles from `CandleStore` which the
browser session or an external feed updates.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


class CandleStore:
    """In-memory OHLCV store keyed by asset symbol."""

    def __init__(self):
        self._data: dict[str, pd.DataFrame] = {}

    def update(self, asset: str, df: pd.DataFrame) -> None:
        need = {"open", "high", "low", "close"}
        if not need.issubset(df.columns):
            raise ValueError(f"OHLCV missing columns: {need - set(df.columns)}")
        self._data[asset] = df.copy()

    def get(self, asset: str, min_bars: int = 50) -> pd.DataFrame | None:
        df = self._data.get(asset)
        if df is None or len(df) < min_bars:
            return None
        return df.copy()

    def load_csv(self, asset: str, path: Path | str) -> pd.DataFrame:
        p = Path(path)
        if not p.is_absolute():
            p = ROOT / p
        df = pd.read_csv(p)
        # normalize column names
        cols = {c.lower(): c for c in df.columns}
        rename = {}
        for want in ("open", "high", "low", "close", "volume", "timestamp", "time", "date"):
            for c in df.columns:
                if c.lower() == want:
                    rename[c] = want if want not in ("time", "date") else "timestamp"
        df = df.rename(columns=rename)
        if "timestamp" in df.columns:
            df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
            df = df.set_index("timestamp")
        self.update(asset, df)
        return df


def parse_payout_text(text: str) -> float | None:
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
    if not m:
        m = re.search(r"(\d+(?:[.,]\d+)?)", text)
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


class QuotexMarketData:
    def __init__(self, page, cfg: dict[str, Any], store: CandleStore | None = None):
        self.page = page
        self.cfg = cfg
        self.selectors = cfg.get("selectors", {})
        self.store = store or CandleStore()

    def read_payout_percent(self) -> float | None:
        """Payout % of the pair currently open (right-hand deal panel header, e.g. '85%')."""
        try:
            v = self.page.evaluate(
                """() => {
                  // Narrow layout: payout is part of the lower trade-panel header "EUR/USD 85%"
                  const H = window.innerHeight, W = window.innerWidth;
                  for (const el of document.querySelectorAll('div, span')) {
                    const t = (el.innerText || '').trim().toUpperCase();
                    const m = t.match(/^[A-Z]{3}\\s*\\/\\s*[A-Z]{3}(?:\\s*\\(OTC\\))?\\s*\\n?\\s*(\\d{2,3})\\s*%$/);
                    if (!m) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0 &&
                        ((r.x > W * 0.72 && r.y < 200) ||
                         (r.y > H * 0.55 && r.y < H * 0.80 && r.x < W * 0.5))) return parseInt(m[1], 10);
                  }
                  // Standalone percentages can be deposit promotions or sentiment,
                  // so only accept a percentage attached to the trade-panel pair.
                  return null;
                }"""
            )
            if v is not None:
                return float(v)
        except Exception as exc:  # noqa: BLE001
            logger.debug("panel payout read failed: %s", exc)
        return self._read_payout_percent_legacy()

    def _read_payout_percent_legacy(self) -> float | None:
        sel = self.selectors.get("payout_label", ".section-deal__profit, .payout")
        try:
            loc = self.page.locator(sel)
            if loc.count() == 0:
                return None
            text = loc.first.inner_text(timeout=3000)
            return parse_payout_text(text)
        except Exception as exc:  # noqa: BLE001
            logger.debug("payout read failed: %s", exc)
            return None

    @staticmethod
    def _asset_labels(asset: str) -> list[str]:
        """Quotex UI shows EUR/USD; config often uses EURUSD."""
        raw = str(asset).strip().upper().replace(" ", "")
        compact = raw.replace("/", "").replace("_", "").replace("-", "")
        labels = [raw, compact]
        if raw.endswith("_OTC") and len(compact) == 9:
            labels.insert(0, f"{compact[:3]}/{compact[3:6]} (OTC)")
        elif len(compact) == 6 and compact.isalpha():
            labels.append(f"{compact[:3]}/{compact[3:]}")
        # de-dupe preserve order
        seen: set[str] = set()
        out: list[str] = []
        for x in labels:
            if x and x not in seen:
                seen.add(x)
                out.append(x)
        return out

    def detect_active_asset(self) -> str | None:
        """Pair currently shown on the trade chart (e.g. EURUSD).

        Reads the right-hand trade panel header (the pair you would be trading). The open-tab
        strip lists every pair, so reading the first match there always returned the first tab.
        """
        try:
            raw = self.page.evaluate(
                """() => {
                  const re = /^([A-Z]{3})\\s*\\/\\s*([A-Z]{3})(\\s*\\(OTC\\))?(\\s*\\n?\\s*\\d+\\s*%)?$/;
                  const W = window.innerWidth;
                  for (const el of document.querySelectorAll('div, span')) {
                    const t = (el.innerText || '').trim().toUpperCase();
                    const m = t.match(re);
                    if (!m) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.x > W * 0.72 && r.y < 160) return m[1] + m[2] + (m[3] ? "_OTC" : "");
                  }
                  // Narrow layout: the trade panel header ("EUR/USD 85%") sits in the lower half of the page
                  const H = window.innerHeight;
                  for (const el of document.querySelectorAll('div, span')) {
                    const t = (el.innerText || '').trim().toUpperCase();
                    const m = t.match(/^([A-Z]{3})\\s*\\/\\s*([A-Z]{3})(\\s*\\(OTC\\))?\\s*\\n?\\s*\\d+\\s*%$/);
                    if (!m) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.y > H * 0.55 && r.y < H * 0.80 && r.x < W * 0.5) return m[1] + m[2] + (m[3] ? "_OTC" : "");
                  }
                  // Narrow/mobile layout: the trade panel lists the open pair right after "PAIR INFORMATION"
                  const full = (document.body.innerText || '').toUpperCase();
                  const mp = full.match(/PAIR INFORMATION[\\s\\S]{0,80}?\\b([A-Z]{3})\\s*\\/\\s*([A-Z]{3})(\\s*\\(OTC\\))?/);
                  if (mp) return mp[1] + mp[2] + (mp[3] ? "_OTC" : "");
                  const body = full.slice(0, 1500);
                  const m2 = body.match(/\\b([A-Z]{3}\\s*\\/\\s*[A-Z]{3})\\b/);
                  return m2 ? m2[1].replace(/\\s+/g, '') : null;
                }"""
            )
            if not raw:
                return None
            return str(raw).replace("/", "").replace(" ", "").upper()
        except Exception:  # noqa: BLE001
            return None

    def _slash_label(self, asset: str) -> str:
        labels = self._asset_labels(asset)
        for lab in labels:
            if "/" in lab:
                return lab
        compact = str(asset).replace("/", "").upper()
        if len(compact) == 6:
            return f"{compact[:3]}/{compact[3:]}"
        return str(asset)

    def _looks_like_trade_control_input(self, cand) -> bool:
        """Skip expiry / stake boxes (e.g. value 00:01:00)."""
        try:
            val = (cand.input_value(timeout=300) or "").strip()
            ph = (cand.get_attribute("placeholder") or "").strip().lower()
            cls = (cand.get_attribute("class") or "").lower()
            if re.search(r"\d{2}:\d{2}", val) or re.search(r"\d{2}:\d{2}", ph):
                return True
            if "investment" in cls or "amount" in cls or "time" in cls or "expiration" in cls:
                return True
            if ph in {"00:00:30", "00:01:00"} or val.replace(" ", "").isdigit():
                # stake often pure digits; still skip bare amount field when class says investment
                if "input-control" in cls and ("opacity" in cls or re.search(r"\d{2}:\d{2}", ph)):
                    return True
        except Exception:  # noqa: BLE001
            return True
        return False

    def _click_open_tab(self, slash: str) -> bool:
        """Click an already-open Quotex pair tab (EUR/USD chip), if present."""
        try:
            hit = self.page.evaluate(
                """(slash) => {
                  const want = String(slash).replace(/\\s+/g, '').toUpperCase();
                  const els = [...document.querySelectorAll('div, span, button, a, li')];
                  for (const el of els) {
                    const raw = (el.innerText || '').trim();
                    if (!raw || raw.length > 24) continue;
                    const t = raw.replace(/\\s+/g, '').toUpperCase();
                    // Exact pair tab, optional payout suffix like EUR/USD\\n85%
                    const head = t.split(/[\\n|]/)[0];
                    const rc = el.getBoundingClientRect();
                    if (rc.y > 140 || rc.x > window.innerWidth * 0.72) continue; // tab strip only
                    if (head.replace(/\\d{2,3}%$/, "") === want) {
                      el.click();
                      return raw;
                    }
                  }
                  return null;
                }""",
                slash,
            )
            if hit:
                self.page.wait_for_timeout(600)
                logger.info("Clicked open tab %s", hit)
                return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("tab click: %s", exc)
        return False

    def ensure_asset_tabs(self, assets: list[str]) -> dict[str, bool]:
        """Open each configured pair as a Quotex chart tab (best-effort)."""
        results: dict[str, bool] = {}
        for asset in assets:
            ok = self.select_asset(asset)
            results[str(asset)] = bool(ok)
            logger.info("Asset tab ensure %s → %s", asset, "OK" if ok else "FAIL")
            self.page.wait_for_timeout(500)
        return results

    def close_asset_picker(self) -> bool:
        """Close the "Select trade pair" modal if a failed switch left it open (it hides the trade panel)."""
        try:
            return bool(self.page.evaluate(
                """() => {
                  const h = [...document.querySelectorAll('*')].find(e => (e.innerText || '').trim() === 'Select trade pair' && e.children.length <= 1);
                  if (!h) return false;
                  let root = h;
                  for (let i = 0; i < 12 && root; i++) {
                    const x = root.querySelector('svg[class*="icon-cross"]');
                    if (x) { const b = x.closest('button') || x; b.click(); return true; }
                    root = root.parentElement;
                  }
                  return false;
                }"""
            ))
        except Exception:  # noqa: BLE001
            return False

    def select_asset(self, asset: str) -> bool:
        ok = self._select_asset_impl(asset)
        if not ok:
            self.close_asset_picker()          # never leave the picker modal covering the trade panel
        return ok

    def _select_asset_impl(self, asset: str) -> bool:
        """Open Quotex asset picker and select pair. Returns False if UI not found."""
        labels = self._asset_labels(asset)
        want = str(asset).replace("/", "").replace(" ", "").upper()
        slash = self._slash_label(asset)

        try:
            active = self.detect_active_asset()
            if active and active == want:
                logger.info("Already on %s", slash)
                return True

            # Prefer switching an already-open tab before opening the Assets modal
            if self._click_open_tab(slash):
                active_tab = self.detect_active_asset()
                if active_tab == want:
                    return True

            # Open asset catalog: + button / Assets (do NOT click a random other pair tab)
            opened = self.page.evaluate(
                """() => {
                  const clickable = [...document.querySelectorAll('button, a, div, span')];
                  const prefer = clickable.find(el => {
                    const t = (el.innerText || '').trim();
                    const c = (el.className || '').toString().toLowerCase();
                    if (t === '+' || t === '＋') return true;
                    if (/^assets?$/i.test(t)) return true;
                    if (c.includes('asset') && (c.includes('add') || c.includes('plus') || c.includes('search'))) return true;
                    if (c.includes('asset') && c.includes('select')) return true;
                    return false;
                  });
                  if (prefer) { prefer.click(); return 'plus'; }
                  return null;
                }"""
            )
            self.page.wait_for_timeout(700)
            # Fallback: click current pair header to open "Select trade pair"
            if not opened:
                opened = self.page.evaluate(
                    """() => {
                      const re = /^[A-Z]{3}\\s*\\/\\s*[A-Z]{3}/;
                      const els = [...document.querySelectorAll('div, span, button')];
                      const cur = els.find(el => {
                        const t = (el.innerText || '').trim();
                        return re.test(t) && t.length < 20;
                      });
                      if (cur) { cur.click(); return 'header'; }
                      return null;
                    }"""
                )
                self.page.wait_for_timeout(700)

            # Search inputs only — never generic expiry/stake text fields
            search_sels = [
                self.selectors.get("asset_search", ""),
                'input[placeholder*="Search" i]',
                'input[placeholder*="Asset" i]',
                'input[placeholder*="Currency" i]',
                'input[type="search"]',
                '[class*="assets"] input[type="text"]',
                '[class*="search"] input',
                ".assets-modal input",
                "[class*='modal'] input[type='text']",
            ]
            box = None
            for sel in search_sels:
                if not sel:
                    continue
                try:
                    loc = self.page.locator(sel)
                    n = min(loc.count(), 8)
                    for i in range(n):
                        cand = loc.nth(i)
                        if not cand.is_visible(timeout=300):
                            continue
                        if self._looks_like_trade_control_input(cand):
                            continue
                        box = cand
                        break
                    if box is not None:
                        break
                except Exception:  # noqa: BLE001
                    continue

            if box is not None:
                try:
                    box.click(timeout=2000, force=True)
                    box.fill("")
                    box.fill(slash)
                    self.page.wait_for_timeout(900)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("asset search fill failed: %s", exc)

            # Click result row (force — overlays are common on Quotex)
            for lab in (slash, *labels):
                try:
                    result = self.page.get_by_text(lab, exact=False)
                    n = min(result.count(), 6)
                    for i in range(n):
                        el = result.nth(i)
                        try:
                            txt = (el.inner_text(timeout=400) or "").strip()
                        except Exception:  # noqa: BLE001
                            continue
                        label = re.match(r"^[A-Z]{3}\s*/?\s*[A-Z]{3}(?:\s*(?:\(OTC\)|_OTC))?", txt.upper())
                        if not label or re.sub(r"\s|/", "", label[0]).replace("(OTC)", "_OTC") != want:
                            continue
                        # Avoid Buy/Sell / huge panels
                        if len(txt) > 40:
                            continue
                        el.click(timeout=3000, force=True)
                        self.page.wait_for_timeout(1000)
                        active2 = self.detect_active_asset()
                        if active2 == want:
                            logger.info("Selected Quotex asset %s (open=%s)", lab, opened)
                            return True
                except Exception:  # noqa: BLE001
                    continue

            # Manual assist: if user already switched the chart, accept it
            active3 = self.detect_active_asset()
            if active3 == want:
                logger.info("Detected manual switch to %s", slash)
                return True

            # Throttle: same asset warning at most once per 3 minutes
            bucket = int(time.time() // 180)
            key = f"_warn_{want}"
            if getattr(self, key, None) != bucket:
                setattr(self, key, bucket)
                logger.warning(
                    "Could not select %s automatically — retrying Assets → %s",
                    asset,
                    slash,
                )
            return False
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not select asset %s: %s", asset, exc)
            return False

    def candles(self, asset: str, min_bars: int = 50) -> pd.DataFrame | None:
        return self.store.get(asset, min_bars=min_bars)

    def read_current_price(self) -> float | None:
        """Best-effort last price from the Quotex trading UI."""
        selectors = [
            self.selectors.get("price_label", ""),
            ".current-price",
            ".chart-price",
            "[class*='currentPrice']",
            "[class*='price-value']",
            ".value__val",
        ]
        for sel in selectors:
            if not sel:
                continue
            try:
                loc = self.page.locator(sel)
                if loc.count() == 0:
                    continue
                text = loc.first.inner_text(timeout=1500)
                m = re.search(r"(\d+[.,]\d+)", text.replace(" ", ""))
                if m:
                    return float(m.group(1).replace(",", "."))
            except Exception as exc:  # noqa: BLE001
                logger.debug("price read %s failed: %s", sel, exc)
        return None

    def set_expiry(self, expiry: str) -> bool:
        """Best-effort expiry selection (1m / 2m / 5m). Returns True if UI reacted."""
        # Verify-only: the trade timer already shows the expiry (e.g. 00:01:00). Clicking "1m" text
        # elsewhere opens the *chart timeframe* menu and breaks the stake step, so never click.
        label = str(expiry).strip().lower()
        try:
            want = int(label.rstrip("m")) * 60
        except ValueError:
            want = 60
        got = self._read_deal_time_seconds()
        if got == want:
            return True
        logger.warning("Trade timer shows %ss but %ss wanted (expiry %s) - not changing via UI", got, want, expiry)
        return False

    def _read_deal_time_seconds(self) -> int | None:
        """Seconds shown in the right-hand deal panel Time box (HH:MM:SS)."""
        try:
            v = self.page.evaluate(
                """() => {
                  for (const el of document.querySelectorAll('input')) {
                    const r = el.getBoundingClientRect();
                    const v = (el.value || '').trim();
                    const m = v.match(/^(\\d{2}):(\\d{2}):(\\d{2})$/);
                    const m2 = v.match(/^(\\d{2}):(\\d{2})$/);   // narrow layout shows HH:MM (00:01 = 1 minute)
                    if (r.width > 0 && r.height > 0 && m)
                      return (+m[1]) * 3600 + (+m[2]) * 60 + (+m[3]);
                    if (r.width > 0 && r.height > 0 && m2 && /time/i.test(el.className || ''))
                      return (+m2[1]) * 3600 + (+m2[2]) * 60;
                  }
                  return null;
                }"""
            )
            return int(v) if v is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _set_expiry_legacy_unused(self, expiry: str) -> bool:
        label = str(expiry).strip().lower()
        # Map to common UI labels
        aliases = {
            "1m": ["1m", "1 min", "60", "M1"],
            "2m": ["2m", "2 min", "120", "M2"],
            "5m": ["5m", "5 min", "300", "M5"],
        }
        candidates = aliases.get(label, [expiry])
        expiry_sel = self.selectors.get("expiry_control", ".section-deal__time, [class*='time-frame'], [class*='expiration']")
        try:
            ctrl = self.page.locator(expiry_sel)
            if ctrl.count() > 0:
                ctrl.first.click(timeout=2000)
                self.page.wait_for_timeout(300)
        except Exception as exc:  # noqa: BLE001
            logger.debug("expiry control click: %s", exc)
        for cand in candidates:
            try:
                opt = self.page.locator(f"text={cand}")
                if opt.count() == 0:
                    continue
                opt.first.click(timeout=2000)
                self.page.wait_for_timeout(400)
                logger.info("Selected expiry ~%s", cand)
                return True
            except Exception:  # noqa: BLE001
                continue
        logger.warning("Could not set expiry %s via UI — using platform default", expiry)
        return False

