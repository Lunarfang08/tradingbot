#!/usr/bin/env bash
# Open a dedicated Chrome for Quotex with remote debugging.
# Cross-platform entrypoint: delegates to scripts/start_quotex_chrome.py
# (macOS / Linux / Windows via Git Bash or WSL).
#
# 1) Run this script
# 2) In that Chrome: solve captcha if needed, sign in, open DEMO trade
# 3) In another terminal: python -m agents.orchestrator --platform quotex --live-demo
#
# Overrides (optional):
#   QUOTEX_CDP_PORT=9222
#   QUOTEX_CHROME_USER_DATA=...
#   QUOTEX_CHROME_BIN=...
#   QUOTEX_CHROME_FLAGS=...
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

if [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  exec "$PROJECT_ROOT/.venv/bin/python" "$PROJECT_ROOT/scripts/start_quotex_chrome.py"
elif [[ -x "$PROJECT_ROOT/.venv/Scripts/python.exe" ]]; then
  exec "$PROJECT_ROOT/.venv/Scripts/python.exe" "$PROJECT_ROOT/scripts/start_quotex_chrome.py"
else
  exec python3 "$PROJECT_ROOT/scripts/start_quotex_chrome.py"
fi
