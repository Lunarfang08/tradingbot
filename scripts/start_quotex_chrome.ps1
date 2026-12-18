# Open Quotex Chrome with CDP on Windows Contabo / local Windows.
# Usage (from repo root):
#   .\scripts\start_quotex_chrome.ps1
# Then sign in to DEMO and start: python -m agents.orchestrator --platform quotex --live-demo

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $Python = "python"
}

& $Python (Join-Path $Root "scripts\start_quotex_chrome.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
