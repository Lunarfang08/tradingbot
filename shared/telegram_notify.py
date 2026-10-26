"""Telegram alerts via Bot API."""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, token: str | None, chat_id: str | None, enabled: bool = True):
        env_flag = os.getenv("TELEGRAM_ENABLED", "true").lower()
        self.token = (token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.enabled = bool(enabled and self.token and self.chat_id and env_flag not in {"0", "false", "no"})
        self.base = f"https://api.telegram.org/bot{self.token}"
        self.timeout = float(os.getenv("TELEGRAM_TIMEOUT", "3"))
        self._fail_count = 0

    def send(self, text: str, *, silent: bool = False, blocking: bool = False) -> bool:
        if not self.enabled:
            logger.debug("Telegram disabled; skip: %s", text[:80])
            return False
        if self._fail_count >= 2:
            # Stop hammering a blocked network
            return False

        def _do() -> bool:
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    r = client.post(
                        f"{self.base}/sendMessage",
                        json={
                            "chat_id": self.chat_id,
                            "text": text,
                            "disable_notification": silent,
                        },
                    )
                    r.raise_for_status()
                    self._fail_count = 0
                    return True
            except Exception as exc:  # noqa: BLE001
                self._fail_count += 1
                logger.warning("Telegram send failed: %s", exc)
                return False

        if blocking:
            return _do()
        threading.Thread(target=_do, daemon=True).start()
        return True

    def notify_entry(self, platform: str, **fields: Any) -> None:
        lines = [f"[{platform}] ENTRY"] + [f"{k}: {v}" for k, v in fields.items()]
        self.send("\n".join(lines))

    def notify_exit(self, platform: str, **fields: Any) -> None:
        lines = [f"[{platform}] EXIT"] + [f"{k}: {v}" for k, v in fields.items()]
        self.send("\n".join(lines))

    def notify_error(self, platform: str, message: str) -> None:
        self.send(f"[{platform}] ERROR\n{message}")

    def notify_limit(self, platform: str, reason: str) -> None:
        self.send(f"[{platform}] RISK LIMIT\n{reason}")

    def notify_status(self, platform: str, message: str) -> None:
        self.send(f"[{platform}] {message}")

    def notify_daily_summary(self, platform: str, metrics: dict[str, Any]) -> None:
        lines = [
            f"[{platform}] DAILY SUMMARY",
            f"as_of: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        ]
        for k, v in metrics.items():
            lines.append(f"{k}: {v}")
        self.send("\n".join(lines), silent=True)

    def notify_weekly_summary(self, platform: str, metrics: dict[str, Any]) -> None:
        lines = [
            f"[{platform}] WEEKLY SUMMARY",
            f"as_of: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        ]
        for k, v in metrics.items():
            lines.append(f"{k}: {v}")
        self.send("\n".join(lines), silent=True)
