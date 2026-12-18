#!/usr/bin/env bash
# One-stack ops helper (demo only). Run each line in its own terminal, or use with tmux.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck disable=SC1091
source .venv/bin/activate

echo "1) Dashboard:     python -m dashboard.app"
echo "2) Quotex Chrome: bash scripts/start_quotex_chrome.sh   # or: python scripts/start_quotex_chrome.py"
echo "   (Windows: .\\scripts\\start_quotex_chrome.ps1 — see scripts/start_full_stack.ps1)"
echo "3) Quotex desk:   TELEGRAM_ENABLED=false python -m agents.orchestrator --platform quotex --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200"
echo "4) Binance desk:  TELEGRAM_ENABLED=false python -m agents.orchestrator --platform binance --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200"
echo "5) Exness bridge: python scripts/exness_status_bridge.py"
echo "6) Exness EA:     attach RaflayExnessEA 1.13 on MT5 DEMO (Algo Trading ON)"
echo "Health:           python scripts/desk_status.py"
echo "Validation:       python scripts/write_demo_validation_report.py"
echo "Freeze Stage B:   python scripts/freeze_protocol_config.py --tag stageB_preflight"
