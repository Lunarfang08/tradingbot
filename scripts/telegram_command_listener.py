#!/usr/bin/env python3
"""Poll Telegram Bot API for /stop (and /status) commands.

Sets emergency_stop=true in config/shared.yaml — same gate as the dashboard.

Usage:
  python scripts/telegram_command_listener.py
  python scripts/telegram_command_listener.py --once
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, load_shared  # noqa: E402
from shared.emergency import set_emergency_stop  # noqa: E402
from shared.logging_utils import setup_logging  # noqa: E402
from shared.telegram_notify import TelegramNotifier  # noqa: E402

logger = logging.getLogger("telegram_commands")
OFFSET_FILE = ROOT / "logs" / "telegram_update_offset.txt"


def _load_offset() -> int:
    try:
        return int(OFFSET_FILE.read_text(encoding="utf-8").strip() or "0")
    except Exception:  # noqa: BLE001
        return 0


def _save_offset(n: int) -> None:
    OFFSET_FILE.parent.mkdir(parents=True, exist_ok=True)
    OFFSET_FILE.write_text(str(n), encoding="utf-8")


def poll_once(token: str, chat_id: str, notify: TelegramNotifier) -> int:
    offset = _load_offset()
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    with httpx.Client(timeout=25) as client:
        r = client.get(url, params={"offset": offset, "timeout": 20, "allowed_updates": '["message"]'})
        r.raise_for_status()
        data = r.json()
    results = data.get("result") or []
    max_id = offset
    for upd in results:
        uid = int(upd.get("update_id") or 0)
        max_id = max(max_id, uid + 1)
        msg = upd.get("message") or {}
        text = str(msg.get("text") or "").strip()
        from_chat = str((msg.get("chat") or {}).get("id") or "")
        if chat_id and from_chat and from_chat != str(chat_id):
            logger.info("Ignoring chat_id=%s (expected %s)", from_chat, chat_id)
            continue
        cmd = text.split()[0].lower() if text else ""
        if cmd in {"/stop", "/emergency_stop", "/halt"}:
            set_emergency_stop(stop=True, disable_trading=True)
            logger.warning("Telegram /stop — emergency_stop set")
            notify.send("[SYSTEM] emergency_stop=true trading_enabled=false (via Telegram /stop)", blocking=True)
        elif cmd in {"/status", "/ping"}:
            shared = load_shared()
            notify.send(
                f"[SYSTEM] trading_enabled={shared.get('trading_enabled')} "
                f"emergency_stop={shared.get('emergency_stop')} "
                f"allow_live_trading={shared.get('allow_live_trading')}",
                blocking=True,
            )
        elif cmd in {"/help"}:
            notify.send("Commands: /stop /status /help", blocking=True)
    if max_id > offset:
        _save_offset(max_id)
    return len(results)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=3.0)
    args = parser.parse_args()
    load_env()
    setup_logging(os.getenv("LOG_LEVEL", "INFO"))
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN missing")
        return 1
    shared = load_shared()
    notify = TelegramNotifier(token, chat_id, enabled=bool(shared.get("telegram", {}).get("enabled", True)))
    logger.info("Listening for Telegram commands (/stop, /status)…")
    while True:
        try:
            n = poll_once(token, chat_id, notify)
            if n:
                logger.info("processed %s updates", n)
        except Exception:  # noqa: BLE001
            logger.exception("poll failed")
        if args.once:
            break
        time.sleep(args.poll_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
