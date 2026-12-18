#!/usr/bin/env python3
"""Open a dedicated Chrome for Quotex with remote debugging (macOS / Linux / Windows).

1) Run this script
2) In that Chrome: solve captcha if needed, sign in, open DEMO trade
3) In another terminal: python -m agents.orchestrator --platform quotex --live-demo

Overrides (optional env):
  QUOTEX_CDP_PORT=9222
  QUOTEX_CHROME_USER_DATA=...
  QUOTEX_CHROME_BIN=...
  QUOTEX_CHROME_FLAGS=...   (extra flags, space-separated)
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.os_compat import default_chrome_user_data, find_chrome_binary, resolve_data_path  # noqa: E402


def main() -> int:
    port = int(os.environ.get("QUOTEX_CDP_PORT") or 9222)
    user_raw = (os.environ.get("QUOTEX_CHROME_USER_DATA") or "").strip()
    user_data = resolve_data_path(user_raw) if user_raw else default_chrome_user_data()
    user_data.mkdir(parents=True, exist_ok=True)

    chrome = find_chrome_binary()
    if chrome is None:
        print("ERROR: Could not find Google Chrome or Chromium.", file=sys.stderr)
        print("Install Chrome, or set QUOTEX_CHROME_BIN to the full binary path.", file=sys.stderr)
        if sys.platform == "win32":
            print(
                r'Example: set QUOTEX_CHROME_BIN=C:\Program Files\Google\Chrome\Application\chrome.exe',
                file=sys.stderr,
            )
        return 1

    url = "https://quotex.com/en/demo-trade"
    extra = [f for f in (os.environ.get("QUOTEX_CHROME_FLAGS") or "").split() if f]
    cmd = [
        str(chrome),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data}",
        "--no-first-run",
        "--no-default-browser-check",
        *extra,
        url,
    ]

    print(f"Chrome:    {chrome}")
    print(f"CDP port:  {port}")
    print(f"User data: {user_data}")
    print(f"Sign in to Quotex DEMO ({url}), then start the bot.")

    # Replace this process with Chrome when possible (Unix). On Windows, exec is limited.
    if sys.platform == "win32":
        # DETACHED_PROCESS keeps Chrome alive after the console closes when started from cmd.
        creationflags = 0
        if hasattr(subprocess, "DETACHED_PROCESS"):
            creationflags |= subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        proc = subprocess.Popen(cmd, cwd=str(ROOT), creationflags=creationflags, close_fds=True)
        print(f"Started Chrome pid={proc.pid} (leaves this window free).")
        return 0

    os.execv(str(chrome), cmd)
    return 0  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
