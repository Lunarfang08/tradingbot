# VPS deployment (demo / testnet)

Keep `allow_live_trading: false` until the Project Owner authorizes live. Use demo Quotex, Exness demo MT5, and Binance demo/testnet only.

This repo is **cross-platform**: same Python desks run on **macOS** (dev) and **Windows Contabo** (full stack with MT5). Prefer the Python Chrome launcher so Mac and Windows share one code path.

| OS | Quotex Chrome | Python desks | Exness MT5 |
|----|---------------|--------------|------------|
| macOS | `bash scripts/start_quotex_chrome.sh` or `python scripts/start_quotex_chrome.py` | `.venv/bin/python` | Wine / separate Windows (unsupported Wine path) |
| Windows Contabo | `.\scripts\start_quotex_chrome.ps1` or `python scripts\start_quotex_chrome.py` | `.venv\Scripts\python.exe` | Native MetaTrader 5 + EA |
| Linux | same as macOS (bash / python) | `.venv/bin/python` | Wine unsupported — use Windows for EA |

Chrome CDP stays `http://127.0.0.1:9222`. Profile data defaults to `logs/quotex_cdp_chrome` under the repo (no hardcoded `/Users/...` paths).

---

## Recommended: Contabo Windows VPS (full stack)

Use **Cloud VPS 4 + Windows** (~4 vCPU / **8 GB RAM** / 100 GB) so Chrome + MT5 + Quotex/Binance desks fit like a local Mac session.

### One-time setup (PowerShell as Administrator where needed)

1. Install **Google Chrome**, **Python 3.11+**, **Git**, **MetaTrader 5**.
2. Clone the repo (example `C:\tradingbot`).
3. Create venv and deps:

```powershell
cd C:\tradingbot
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

4. Copy `.env` (never commit). Keep `allow_live_trading: false`.
5. Print the runbook: `.\scripts\start_full_stack.ps1`

### Everyday run (four windows / dashboard Start buttons)

```powershell
.\.venv\Scripts\Activate.ps1
python -m dashboard.app
.\scripts\start_quotex_chrome.ps1
# Sign in to Quotex DEMO in that Chrome, open /en/demo-trade
$env:TELEGRAM_ENABLED='false'; python -m agents.orchestrator --platform quotex --live-demo
$env:TELEGRAM_ENABLED='false'; python -m agents.orchestrator --platform binance --live-demo
python scripts\exness_status_bridge.py
```

Dashboard Start/Stop uses the same Python Chrome launcher and Windows-safe process kill (`taskkill`), so Mac and Contabo share `shared/desk_controls.py`.

### Exness MT5 EA (on the same Windows box)

1. Log into Exness **demo** (`EXNESS_MT5_LOGIN` + server name).
2. Copy `exness/*.mq5` + `exness/*.mqh` into `MQL5/Experts` (and include path as needed).
3. Copy `data/news_calendar.csv` → `MQL5/Files/news_calendar.csv`.
4. Compile `RaflayExnessEA.mq5`, attach to EURUSD M15 demo chart.
5. Allow WebRequest URLs for Telegram if notifications are enabled.
6. Keep Algo Trading ON. Do not rely on `scripts/setup_exness_mt5.sh` (Wine/Linux only).

### RDP / 24×7 tip

Closing Remote Desktop can stop GUI apps (Chrome, MT5). Keep a disconnected session, use auto-logon + startup tasks, or a tool that leaves Session 0 apps running. Confirm CDP `:9222` and MT5 stay up after you disconnect.

---

## Linux VPS (Quotex + Binance + dashboard only)

Skip this path if you need Exness MT5 on the same machine.

1. Provision Ubuntu 22.04+, install Python 3.11+, git.
2. Clone the repo, create `.venv`, `pip install -r requirements.txt`, `playwright install chromium`.
3. Copy `.env` securely. Set `config/*/yaml` as needed.
4. Run under **systemd** (examples):

```ini
# /etc/systemd/system/raflay-dashboard.service
[Unit]
Description=RAFLAY dashboard
After=network.target

[Service]
WorkingDirectory=/opt/tradingbot
ExecStart=/opt/tradingbot/.venv/bin/python -m dashboard.app
Restart=on-failure
EnvironmentFile=/opt/tradingbot/.env

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/raflay-sentinel-quotex.service
[Unit]
Description=RAFLAY Sentinel Quotex demo
After=network.target

[Service]
WorkingDirectory=/opt/tradingbot
ExecStart=/opt/tradingbot/.venv/bin/python -m agents.orchestrator --platform quotex --live-demo
Restart=on-failure
EnvironmentFile=/opt/tradingbot/.env

[Install]
WantedBy=multi-user.target
```

Optional: `scripts/telegram_command_listener.py` as another unit for `/stop`.

Quotex tip: start Chrome with `python scripts/start_quotex_chrome.py` (or the `.sh` wrapper), sign in on DEMO, then start the desk. For headless-only later: save storage state after a headed login, then set `session.headless: true`.

---

## macOS (local development)

Same as before:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
bash scripts/start_quotex_chrome.sh   # or: python scripts/start_quotex_chrome.py
python -m dashboard.app
python -m agents.orchestrator --platform quotex --live-demo
```

`config/quotex.yaml` uses a **repo-relative** `chrome_user_data_dir` (`logs/quotex_chrome_profile`) so the same file works on Mac and Contabo.

---

## Safety

- Dashboard emergency stop and Telegram `/stop` both set `emergency_stop: true`.
- Do not enable Binance withdrawal permissions on bot API keys.
- Rotate credentials if they were shared in insecure chat.
- One VPS + one `.env` per client — never reuse your Mac secrets on a client box.
