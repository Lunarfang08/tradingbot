#!/usr/bin/env bash
# Open a dedicated Chrome for Quotex with remote debugging.
# 1) Run this script
# 2) In that Chrome: solve captcha if needed, sign in, open DEMO trade
# 3) In another terminal: python -m agents.orchestrator --platform quotex --live-demo
set -euo pipefail
PORT="${QUOTEX_CDP_PORT:-9222}"
USER_DATA="${QUOTEX_CHROME_USER_DATA:-$HOME/Desktop/tradingbot/logs/quotex_cdp_chrome}"
mkdir -p "$USER_DATA"
echo "Starting Chrome on CDP port $PORT"
echo "User data: $USER_DATA"
echo "Sign in to Quotex DEMO (https://quotex.com/en/demo-trade), then start the bot."
exec "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --remote-debugging-port="$PORT" \
  --user-data-dir="$USER_DATA" \
  --no-first-run \
  --no-default-browser-check \
  "https://quotex.com/en/demo-trade"
