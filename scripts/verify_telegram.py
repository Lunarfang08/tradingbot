#!/usr/bin/env python3
"""Send a test Telegram message using .env credentials."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, require_env  # noqa: E402
from shared.telegram_notify import TelegramNotifier  # noqa: E402


def main() -> int:
    load_env()
    creds = require_env("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
    tg = TelegramNotifier(creds["TELEGRAM_BOT_TOKEN"], creds["TELEGRAM_CHAT_ID"])
    ok = tg.send("✅ RAFLAY trading bot Telegram link OK (demo setup).")
    print("Sent:" if ok else "FAILED:", ok)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
