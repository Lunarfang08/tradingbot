#!/usr/bin/env bash
# Set up the Exness MT5 Expert Advisor on Linux through Wine.
#
# MT5 and MetaEditor are Windows programs. On Linux they run under Wine. This script:
#   1. checks that a WineHQ build is installed (needs sudo; see the message it prints),
#   2. creates a Wine prefix for MT5,
#   3. downloads the MetaQuotes installer and runs it once (you click through it),
#   4. copies exness/*.mq5 and exness/*.mqh into MT5's MQL5/Experts folder,
#   5. copies data/news_calendar.csv into MQL5/Files,
#   6. compiles RaflayExnessEA.mq5 with MetaEditor and checks the log for errors.
#
# It does NOT log in, attach the EA to a chart, or enable trading. Do those in MT5 yourself,
# on a demo account only. The EA refuses to start on anything except a demo account.
#
# Usage:  bash scripts/setup_exness_mt5.sh
# Optional: MT5_WINEPREFIX=/path  to change the Wine prefix (default: ~/.wine-mt5)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${MT5_WINEPREFIX:-$HOME/.wine-mt5}"
CACHE="$HOME/.cache/tradingbot"
INSTALLER_URL="https://download.mql5.com/cdn/web/metaquotes.ltd/mt5/mt5setup.exe"
MT5_DIR="$PREFIX/drive_c/Program Files/MetaTrader 5"

step() { echo; echo "== $*"; }

step "1/6 Checking Wine"
if ! command -v wine >/dev/null 2>&1; then
  cat >&2 <<'MSG'
Wine is not installed. Install WineHQ stable (Ubuntu 22.04), then re-run this script:

  sudo dpkg --add-architecture i386
  sudo mkdir -pm755 /etc/apt/keyrings
  sudo wget -O /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key
  sudo wget -NP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/ubuntu/dists/jammy/winehq-jammy.sources
  sudo apt update
  sudo apt install --install-recommends winehq-stable
MSG
  exit 1
fi
echo "wine: $(wine --version)"

step "2/6 Wine prefix"
export WINEPREFIX="$PREFIX"
export WINEARCH=win64
if [[ ! -d "$PREFIX" ]]; then
  wineboot -i >/dev/null 2>&1 || true
  echo "created $PREFIX"
else
  echo "using existing $PREFIX"
fi

step "3/6 MetaTrader 5"
if [[ -f "$MT5_DIR/terminal64.exe" ]]; then
  echo "MT5 already installed at $MT5_DIR"
else
  mkdir -p "$CACHE"
  INSTALLER="$CACHE/mt5setup.exe"
  if [[ ! -f "$INSTALLER" ]]; then
    curl -fsSL -o "$INSTALLER" "$INSTALLER_URL"
  fi
  echo "Running the MT5 installer. Click through it, keep the default folder, and close MT5 when it finishes."
  wine "$INSTALLER" || true
  if [[ ! -f "$MT5_DIR/terminal64.exe" ]]; then
    echo "MT5 was not found at $MT5_DIR after install. Re-run this script once the install has finished." >&2
    exit 1
  fi
fi
METAEDITOR="$MT5_DIR/MetaEditor64.exe"
[[ -f "$METAEDITOR" ]] || METAEDITOR="$MT5_DIR/metaeditor64.exe"
[[ -f "$METAEDITOR" ]] || { echo "MetaEditor not found in $MT5_DIR" >&2; exit 1; }

step "4/6 Copy EA source into MQL5/Experts"
EA_DIR="$MT5_DIR/MQL5/Experts/RaflayExness"
mkdir -p "$EA_DIR"
cp "$ROOT"/exness/*.mq5 "$ROOT"/exness/*.mqh "$EA_DIR/"
echo "copied to $EA_DIR"
mkdir -p "$MT5_DIR/MQL5/Presets"
cp "$ROOT/config/exness.ini" "$MT5_DIR/MQL5/Presets/RaflayExnessDemo.set"

step "5/6 Copy news calendar into MQL5/Files"
mkdir -p "$MT5_DIR/MQL5/Files"
cp "$ROOT/data/news_calendar.csv" "$MT5_DIR/MQL5/Files/"
echo "copied news_calendar.csv"

step "6/6 Compile RaflayExnessEA.mq5"
EA_SRC_WIN="$(winepath -w "$EA_DIR/RaflayExnessEA.mq5")"
LOG="$EA_DIR/compile.log"
rm -f "$LOG"
wine "$METAEDITOR" /compile:"$EA_SRC_WIN" /log:"$(winepath -w "$LOG")" >/dev/null 2>&1 || true
sleep 2
if [[ -f "$LOG" ]]; then
  # MetaEditor writes UTF-16 logs
  iconv -f UTF-16 -t UTF-8 "$LOG" 2>/dev/null | tail -5 || cat "$LOG" | tail -5
  if iconv -f UTF-16 -t UTF-8 "$LOG" 2>/dev/null | grep -q "0 error(s)"; then
    echo "COMPILE OK"
  else
    echo "COMPILE NOT CONFIRMED. Check $LOG" >&2
    exit 1
  fi
else
  echo "No compile log was written. Open MetaEditor and compile RaflayExnessEA.mq5 by hand." >&2
  exit 1
fi

cat <<MSG

Done. Next steps in MetaTrader 5 (demo account only):
  1. File -> Login to Trade Account: use EXNESS_MT5_LOGIN / EXNESS_MT5_PASSWORD / EXNESS_MT5_SERVER from .env.
     Check the account is a DEMO account before continuing.
  2. Open the EURUSDm M15 chart (use the broker's EURUSD symbol if the suffix differs).
  3. Navigator -> Expert Advisors -> RaflayExness -> RaflayExnessEA, drag it onto the chart.
  4. In Inputs, Load RaflayExnessDemo.set from the MQL5/Presets folder.
  5. Turn on the "Algo Trading" button in the toolbar.
The EA refuses to start on a real account and prints the reason in the Experts log.
MSG
