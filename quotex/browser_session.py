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

    def start(self) -> Page:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        headless = bool(self.session_cfg.get("headless", False))
        slow_mo = int(self.session_cfg.get("slow_mo_ms", 0))
        self.browser = self._pw.chromium.launch(headless=headless, slow_mo=slow_mo)
        if STATE_FILE.exists():
            self.context = self.browser.new_context(storage_state=str(STATE_FILE))
            logger.info("Restored Quotex browser storage state")
        else:
            self.context = self.browser.new_context()
        self.context.set_default_timeout(int(self.session_cfg.get("navigation_timeout_ms", 60000)))
        self.page = self.context.new_page()
        self.login()
        return self.page

    def login(self) -> None:
        assert self.page is not None
        url = self.cfg.get("base_url", "https://qxbroker.com/en/sign-in")
        logger.info("Opening Quotex login: %s", url)
        self.page.goto(url, wait_until="domcontentloaded")

        # If already logged in (session restored), skip form
        if self._looks_logged_in():
            logger.info("Already logged in via saved session")
            self._ensure_demo_mode()
            self._save_state()
            return

        email_sel = self.selectors.get("email_input", 'input[type="email"]')
        pass_sel = self.selectors.get("password_input", 'input[type="password"]')
        btn_sel = self.selectors.get("login_button", 'button[type="submit"]')

        self.page.wait_for_selector(email_sel, timeout=30000)
        self.page.fill(email_sel, self.email)
        self.page.fill(pass_sel, self.password)
        self.page.click(btn_sel)
        self.page.wait_for_timeout(5000)

        if not self._looks_logged_in():
            # Captcha / 2FA / UI change — do not bypass; surface clearly
            raise RuntimeError(
                "Quotex login did not reach the trading screen. "
                "Complete any captcha/verification manually in the opened browser, "
                "then re-run. Selectors may need updating if the site UI changed."
            )

        self._ensure_demo_mode()
        self._save_state()
        logger.info("Quotex login OK (mode=%s)", self.cfg.get("account_mode", "demo"))

    def _looks_logged_in(self) -> bool:
        assert self.page is not None
        url = self.page.url.lower()
        if "trade" in url or "cabinet" in url or "demo" in url:
            return True
        # Heuristic: presence of deal / chart area
        try:
            return self.page.locator("canvas, .chart, #chart").count() > 0
        except Exception:  # noqa: BLE001
            return False

    def _ensure_demo_mode(self) -> None:
        assert self.page is not None
        mode = str(self.cfg.get("account_mode", "demo")).lower()
        if mode in {"real", "live"}:
            raise RuntimeError(
                "Refusing Quotex real/live mode. Set account_mode: demo until owner allows live."
            )
        demo_sel = self.selectors.get("demo_switch", "text=Demo")
        try:
            loc = self.page.locator(demo_sel)
            if loc.count() > 0:
                loc.first.click(timeout=3000)
                self.page.wait_for_timeout(1000)
                logger.info("Switched / confirmed Demo mode")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not click Demo switch automatically: %s", exc)

    def _save_state(self) -> None:
        assert self.context is not None
        self.context.storage_state(path=str(STATE_FILE))

    def reconnect(self) -> Page:
        logger.info("Reconnecting Quotex session…")
        self.close()
        return self.start()

    def close(self) -> None:
        try:
            if self.context:
                self._save_state()
        except Exception:  # noqa: BLE001
            pass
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


def credentials_from_env() -> tuple[str, str]:
    email = os.getenv("QUOTEX_EMAIL", "")
    password = os.getenv("QUOTEX_PASSWORD", "")
    if not email or not password:
        raise RuntimeError("QUOTEX_EMAIL / QUOTEX_PASSWORD missing in .env")
    return email, password
