#!/usr/bin/env bash
# Open a dedicated Chrome for Quotex with remote debugging.
# Works on macOS and Linux.
# 1) Run this script
# 2) In that Chrome: solve captcha if needed, sign in, open DEMO trade
# 3) In another terminal: python -m agents.orchestrator --platform quotex --live-demo
#
# Overrides (optional):
#   QUOTEX_CDP_PORT=9222            remote debugging port
#   QUOTEX_CHROME_USER_DATA=...     Chrome profile directory
#   QUOTEX_CHROME_BIN=...           full path to the Chrome/Chromium binary
set -euo pipefail

PORT="${QUOTEX_CDP_PORT:-9222}"
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USER_DATA="${QUOTEX_CHROME_USER_DATA:-$PROJECT_ROOT/logs/quotex_cdp_chrome}"
URL="https://quotex.com/en/demo-trade"

# Locate a Chrome/Chromium binary for the current OS.
find_chrome() {
  if [[ -n "${QUOTEX_CHROME_BIN:-}" ]]; then
    echo "$QUOTEX_CHROME_BIN"
    return 0
  fi
  case "$(uname -s)" in
    Darwin)
      local candidates=(
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        "/Applications/Chromium.app/Contents/MacOS/Chromium"
        "$HOME/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
      )
      for c in "${candidates[@]}"; do
        [[ -x "$c" ]] && { echo "$c"; return 0; }
      done
      ;;
    Linux)
      local names=(google-chrome google-chrome-stable chromium chromium-browser)
      for n in "${names[@]}"; do
        if command -v "$n" >/dev/null 2>&1; then
          command -v "$n"
          return 0
        fi
      done
      ;;
  esac
  return 1
}

CHROME_BIN="$(find_chrome)" || {
  echo "ERROR: Could not find Google Chrome or Chromium." >&2
  echo "Install it, or set QUOTEX_CHROME_BIN to the binary path." >&2
  exit 1
}

mkdir -p "$USER_DATA"
echo "Chrome:    $CHROME_BIN"
echo "CDP port:  $PORT"
echo "User data: $USER_DATA"
echo "Sign in to Quotex DEMO ($URL), then start the bot."

exec "$CHROME_BIN" \
  --remote-debugging-port="$PORT" \
  --user-data-dir="$USER_DATA" \
  --no-first-run \
  --no-default-browser-check \
  ${QUOTEX_CHROME_FLAGS:-} \
  "$URL"
