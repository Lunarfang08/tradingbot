"""Playwright session: login, keep-alive, reconnect (no security bypass)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ROOT / "logs" / "quotex_browser"
STATE_FILE = STATE_DIR / "storage_state.json"


class QuotexSession:
    def __init__(self, cfg: dict[str, Any], email: str, password: str):
        self.cfg = cfg
        self.email = email
        self.password = password
        self._pw: Playwright | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.selectors = cfg.get("selectors", {})
        self.session_cfg = cfg.get("session", {})
        self._persistent = False
        self._cdp = False

    def start(self) -> Page:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        headless = bool(self.session_cfg.get("headless", False))
        slow_mo = int(self.session_cfg.get("slow_mo_ms", 0))
        timeout = int(self.session_cfg.get("navigation_timeout_ms", 60000))

        # Preferred: attach to Chrome you already opened + signed into (no new captcha browser).
        cdp_url = str(self.session_cfg.get("cdp_url") or "").strip()
        use_cdp = bool(self.session_cfg.get("connect_cdp", False)) or bool(cdp_url)
        if use_cdp:
            endpoint = cdp_url or "http://127.0.0.1:9222"
            logger.info("Connecting to existing Chrome via CDP %s", endpoint)
            try:
                self.browser = self._pw.chromium.connect_over_cdp(endpoint, no_defaults=True)
            except Exception as exc:  # noqa: BLE001
                from shared.os_compat import chrome_launcher_hint

                raise RuntimeError(
                    f"Cannot connect to Chrome at {endpoint}. "
                    "Start Chrome with remote debugging first "
                    f"({chrome_launcher_hint()}), sign in to Quotex demo, then re-run."
                ) from exc
            self._cdp = True
            self._persistent = True
            self.context = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
            self.context.set_default_timeout(timeout)
            # Prefer an already-open Quotex demo-trade tab, then any Quotex tab
            self.page = None
            fallback = None
            for p in self.context.pages:
                try:
                    u = (p.url or "").lower()
                    if "demo-trade" in u and ("quotex.com" in u or "qxbroker.com" in u):
                        self.page = p
                        break
                    if fallback is None and ("quotex.com" in u or "qxbroker.com" in u):
                        fallback = p
                except Exception:  # noqa: BLE001
                    continue
            if self.page is None:
                self.page = fallback or (
                    self.context.pages[0] if self.context.pages else self.context.new_page()
                )
        else:
            # Optional: launch installed Google Chrome with a profile directory.
            use_chrome = bool(self.session_cfg.get("use_system_chrome", False))
            user_data = str(self.session_cfg.get("chrome_user_data_dir") or "").strip()
            if use_chrome and user_data:
                from shared.os_compat import resolve_data_path

                profile_dir = str(self.session_cfg.get("chrome_profile_directory") or "Default")
                data_path = resolve_data_path(user_data)
                if not data_path.exists():
                    raise RuntimeError(f"Chrome user data dir not found: {data_path}")
                logger.info(
                    "Launching system Chrome profile=%s user_data=%s "
                    "(close ALL Chrome windows first)",
                    profile_dir,
                    data_path,
                )
                self.context = self._pw.chromium.launch_persistent_context(
                    user_data_dir=str(data_path),
                    channel="chrome",
                    headless=headless,
                    slow_mo=slow_mo,
                    args=[f"--profile-directory={profile_dir}"],
                    viewport={"width": 1280, "height": 800},
                )
                self._persistent = True
                self.browser = None
                self.context.set_default_timeout(timeout)
                self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            else:
                self.browser = self._pw.chromium.launch(headless=headless, slow_mo=slow_mo)
                if STATE_FILE.exists():
                    self.context = self.browser.new_context(storage_state=str(STATE_FILE))
                    logger.info("Restored Quotex browser storage state")
                else:
                    self.context = self.browser.new_context()
                self._persistent = False
                self.context.set_default_timeout(timeout)
                self.page = self.context.new_page()

        self.login()
        return self.page

    def login(self) -> None:
        assert self.page is not None
        # Attached / profile Chrome: reuse open session; avoid bouncing to sign-in if possible.
        if self._persistent or self._cdp:
            if self._looks_logged_in():
                logger.info("Already logged in (manual Chrome session)")
                self._after_login()
                return
            demo_url = str(
                self.cfg.get("demo_trade_url")
                or "https://quotex.com/en/demo-trade"
            )
            # Already on a Quotex trade page — do not jump to a different host.
            try:
                cur = (self.page.url or "").lower()
            except Exception:  # noqa: BLE001
                cur = ""
            if ("quotex.com" in cur or "qxbroker.com" in cur) and (
                "demo-trade" in cur or "/trade" in cur
            ):
                logger.info("Already on trade desk (%s) — keeping this tab", cur)
                self._after_login()
                return
            logger.info("Opening Quotex demo desk: %s", demo_url)
            self.page.goto(demo_url, wait_until="domcontentloaded")
            if self._looks_logged_in():
                logger.info("Already logged in via Chrome session")
                self._after_login()
                return
            logger.info(
                "Not on trade desk yet — solve captcha/sign in manually in THIS Chrome window "
                "(bot will wait)."
            )

        url = self.cfg.get("base_url", "https://quotex.com/en/sign-in")
        logger.info("Opening Quotex login: %s", url)
        self.page.goto(url, wait_until="domcontentloaded")

        # If already logged in (session restored), skip form
        if self._looks_logged_in():
            logger.info("Already logged in via saved session")
            self._after_login()
            return

        email_sel = self.selectors.get("email_input", 'input[type="email"], input[name="email"]')
        pass_sel = self.selectors.get("password_input", 'input[type="password"]')
        btn_sel = self.selectors.get("login_button", 'button[type="submit"]')
        wait_ms = int(self.session_cfg.get("login_wait_ms", 120_000))
        deadline = wait_ms
        step = 2000
        elapsed = 0

        # Auto-login is OFF unless explicitly enabled (session.auto_login: true or QUOTEX_AUTO_LOGIN=1)
        auto_login = bool(self.session_cfg.get("auto_login", False)) or os.getenv("QUOTEX_AUTO_LOGIN", "").strip().lower() in {"1", "true", "yes", "on"}
        filled = not auto_login

        logger.info(
            "Waiting up to %ss for trading screen — %s",
            wait_ms // 1000,
            "auto-login is enabled" if auto_login else "sign in manually in the browser (captcha/2FA OK); auto-login is off",
        )

        while elapsed < deadline:
            if self._looks_logged_in():
                logger.info("Trading screen detected (manual or auto login)")
                self._after_login()
                return

            if not filled:
                try:
                    email_loc = self.page.locator(email_sel).first
                    if email_loc.is_visible(timeout=500):
                        email_loc.fill(self.email)
                        self.page.locator(pass_sel).first.fill(self.password)
                        self.page.locator(btn_sel).first.click(timeout=5000)
                        filled = True
                        logger.info("Submitted login form; waiting for trade UI / captcha…")
                except Exception:  # noqa: BLE001
                    pass

            self.page.wait_for_timeout(step)
            elapsed += step

        if not self._looks_logged_in():
            raise RuntimeError(
                "Quotex login did not reach the trading screen within "
                f"{wait_ms // 1000}s. Sign in manually in the opened browser "
                "(captcha/2FA), stay on the trade page, then re-run."
            )

        self._after_login()

    def _after_login(self) -> None:
        self._ensure_demo_mode()
        # A demo URL alone does not prove the trading controls finished loading.
        for label in ("Buy", "Sell"):
            try:
                self.page.get_by_text(label, exact=True).first.wait_for(state="visible", timeout=30000)
            except Exception as exc:
                raise RuntimeError("Quotex demo trade panel is not ready. Complete login/captcha and wait for Buy/Sell controls.") from exc
        self._save_state()
        logger.info("Quotex login OK (mode=%s url=%s)", self.cfg.get("account_mode", "demo"), self.page.url)

    def _looks_logged_in(self) -> bool:
        assert self.page is not None
        try:
            if self.page.is_closed():
                return False
            url = self.page.url.lower()
        except Exception:  # noqa: BLE001
            return False
        # Tournaments / promo pages are logged-in but NOT the trade desk
        if "tournament" in url:
            return False
        # /en/trade, /en/demo-trade, cabinet — not sign-in / settings alone
        if any(p in url for p in ("/trade", "demo-trade", "/cabinet")):
            return True
        if "sign-in" in url or "sign_in" in url or "/login" in url:
            return False
        # Heuristic: chart / deal panel present
        try:
            return self.page.locator("canvas, .chart, #chart, .section-deal").count() > 0
        except Exception:  # noqa: BLE001
            return False

    def ensure_trade_page(self) -> bool:
        """If Quotex bounced to Tournaments/settings, soft-nav back to demo-trade."""
        assert self.page is not None
        try:
            url = self.page.url.lower()
        except Exception:  # noqa: BLE001
            return False
        if "demo-trade" in url or (url.rstrip("/").endswith("/trade") and "tournament" not in url):
            return True
        if "tournament" in url or "trade" not in url:
            demo_url = str(
                self.cfg.get("demo_trade_url")
                or "https://quotex.com/en/demo-trade"
            )
            logger.warning("Off trade desk (%s) — navigating back to %s", url, demo_url)
            try:
                self.page.goto(demo_url, wait_until="domcontentloaded")
                self.page.wait_for_timeout(1200)
                self._ensure_demo_mode()
                self._save_state()
                return "demo-trade" in self.page.url.lower() or "trade" in self.page.url.lower()
            except Exception as exc:  # noqa: BLE001
                logger.error("ensure_trade_page failed: %s", exc)
                return False
        return True

    def is_live_account_ui(self) -> bool:
        """True unless the UI positively proves demo mode (fail-closed).

        Current Quotex often omits the literal \"DEMO ACCOUNT\" string from
        ``innerText``. Reliable demo proofs:
          - path contains ``demo-trade`` (dedicated demo desk), and/or
          - document title is \"Demo trading | …\", and/or
          - explicit DEMO ACCOUNT label
        An explicit LIVE/REAL badge on a non-demo-trade URL is live.
        Missing DOM / eval errors → live.
        """
        assert self.page is not None
        try:
            url = (self.page.url or "").lower()
        except Exception:  # noqa: BLE001
            return True
        try:
            title = ""
            try:
                title = str(self.page.title() or "").upper()
            except Exception:  # noqa: BLE001
                title = ""
            snippet = self.page.evaluate(
                "() => (document.body.innerText || '') + ' ' + (document.title || '')"
            )
            text = str(snippet or "").upper()
            if not title and text:
                # title may already be appended by the evaluate above
                title = text.split("\n")[0][:80]
            has_demo_label = "DEMO ACCOUNT" in text
            has_demo_title = "DEMO TRADING" in title or "DEMO TRADING" in text
            has_live_label = "LIVE ACCOUNT" in text or "REAL ACCOUNT" in text
            on_demo_path = "demo-trade" in url

            # Live desk URL without demo path.
            on_live_path = (
                not on_demo_path
                and ("/trade" in url or url.rstrip("/").endswith("trade"))
                and "demo" not in url
            )

            if has_live_label and not on_demo_path and not has_demo_label and not has_demo_title:
                return True
            if on_demo_path:
                # Quotex /en/demo-trade is the demo desk even when badge text is absent.
                return False
            if has_demo_label or has_demo_title:
                return False
            if has_live_label or on_live_path:
                return True
            return True
        except Exception:
            return True

    def _ensure_demo_mode(self) -> None:
        assert self.page is not None
        mode = str(self.cfg.get("account_mode", "demo")).lower()
        if mode in {"real", "live"}:
            raise RuntimeError(
                "Refusing Quotex real/live mode. Set account_mode: demo until owner allows live."
            )
        # Prefer dedicated demo-trade URL (quotex.com)
        try:
            cur = self.page.url.lower()
            # Stay on quotex.com if already trading (demo or trade URL).
            if "demo-trade" in cur:
                pass
            else:
                demo_url = str(
                    self.cfg.get("demo_trade_url")
                    or "https://quotex.com/en/demo-trade"
                )
                logger.info("Navigating to demo trade UI: %s", demo_url)
                self.page.goto(demo_url, wait_until="domcontentloaded")
                self.page.wait_for_timeout(1500)
        except Exception as exc:  # noqa: BLE001
            logger.warning("demo-trade navigation failed: %s", exc)

        # Open account menu and pick Demo if still on live
        for attempt in range(3):
            if not self.is_live_account_ui():
                logger.info("Demo account confirmed in UI")
                return
            logger.warning("LIVE account detected — attempt %s to switch to Demo", attempt + 1)
            try:
                # Click balance / account badge to open switcher
                for sel in (
                    "text=LIVE ACCOUNT",
                    "text=Live account",
                    "text=/\\$/",
                    "[class*='balance']",
                    "[class*='account-info']",
                ):
                    loc = self.page.locator(sel)
                    if loc.count() > 0:
                        loc.first.click(timeout=2500)
                        self.page.wait_for_timeout(600)
                        break
                demo_opt = self.page.locator("text=Demo account, text=DEMO ACCOUNT, text=Demo")
                if demo_opt.count() > 0:
                    demo_opt.first.click(timeout=3000)
                    self.page.wait_for_timeout(1200)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Demo switch click failed: %s", exc)

        if self.is_live_account_ui():
            raise RuntimeError(
                "Quotex UI is still on LIVE / real account. "
                "In the Chromium window open the balance menu and select DEMO ACCOUNT ($2000), "
                "then re-run --live-demo. Refusing to continue on live money."
            )

    def _save_state(self) -> None:
        assert self.context is not None
        # Persistent / CDP Chrome already stores cookies; skip playwright storage export.
        if self._persistent or self._cdp:
            return
        self.context.storage_state(path=str(STATE_FILE))

    def reconnect(self) -> Page:
        logger.info("Reconnecting Quotex session…")
        self.close()
        return self.start()

    def close(self) -> None:
        try:
            if self.context and not self._persistent and not self._cdp:
                self._save_state()
        except Exception:  # noqa: BLE001
            pass
        # CDP: disconnect Playwright only — do not kill the user's Chrome.
        if self._cdp:
            try:
                if self._pw:
                    self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
            self.page = self.context = self.browser = self._pw = None
            self._persistent = False
            self._cdp = False
            return
        for obj in (self.context, self.browser):
            try:
                if obj:
                    obj.close()
            except Exception:  # noqa: BLE001
                pass
        if self._pw:
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
        self.page = self.context = self.browser = self._pw = None
        self._persistent = False
        self._cdp = False


def credentials_from_env() -> tuple[str, str]:
    email = os.getenv("QUOTEX_EMAIL", "")
    password = os.getenv("QUOTEX_PASSWORD", "")
    if not email or not password:
        raise RuntimeError("QUOTEX_EMAIL / QUOTEX_PASSWORD missing in .env")
    return email, password
