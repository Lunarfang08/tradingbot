# One-stack ops helper for Windows Contabo (demo only).
# Run each command in its own PowerShell / terminal window.

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

Write-Host "1) Dashboard:     $Python -m dashboard.app"
Write-Host "2) Quotex Chrome: .\scripts\start_quotex_chrome.ps1   # then DEMO login"
Write-Host "3) Quotex desk:   `$env:TELEGRAM_ENABLED='false'; $Python -m agents.orchestrator --platform quotex --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200"
Write-Host "4) Binance desk:  `$env:TELEGRAM_ENABLED='false'; $Python -m agents.orchestrator --platform binance --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200"
Write-Host "5) Exness bridge: $Python scripts\exness_status_bridge.py"
Write-Host "6) Exness EA:     attach RaflayExnessEA on MT5 DEMO (Algo Trading ON)"
Write-Host "Health:           $Python scripts\desk_status.py"
Write-Host "Validation:       $Python scripts\write_demo_validation_report.py"
Write-Host "Freeze Stage B:   $Python scripts\freeze_protocol_config.py --tag stageB_preflight"
Write-Host ""
Write-Host "Tip: keep RDP session alive or use Task Scheduler so Chrome/MT5 survive disconnect."
