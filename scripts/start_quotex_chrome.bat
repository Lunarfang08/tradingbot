@echo off
REM Open Quotex Chrome with CDP (Windows). Prefer the .ps1 or the Python script.
cd /d "%~dp0\.."
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "scripts\start_quotex_chrome.py"
) else (
  python "scripts\start_quotex_chrome.py"
)
