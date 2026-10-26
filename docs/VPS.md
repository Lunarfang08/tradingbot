# VPS deployment (demo / testnet)

Keep `allow_live_trading: false` until the Project Owner authorizes live. Use demo Quotex, Exness demo MT5, and Binance demo/testnet only.

## Python bots (Quotex Sentinel / Binance / dashboard)

1. Provision a Linux VPS (Ubuntu 22.04+), install Python 3.11+, git.
2. Clone the repo, create `.venv`, `pip install -r requirements.txt`, `playwright install chromium`.
3. Copy `.env` securely (never commit). Set `config/*/yaml` as needed.
4. Run under **systemd** user services (examples):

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

Quotex Playwright tip: first login with `session.headless: false` (VNC), save storage state, then set `headless: true`.

## Exness MT5 EA

MT5 Expert Advisors need a **Windows** VPS (or Wine — unsupported here).

1. Install MetaTrader 5, log into Exness **demo** (`EXNESS_MT5_LOGIN` + server name).
2. Copy `exness/*.mq5` + `exness/*.mqh` into `MQL5/Experts` (and include path as needed).
3. Copy `data/news_calendar.csv` → `MQL5/Files/news_calendar.csv`.
4. Compile `RaflayExnessEA.mq5`, attach to EURUSD M15 demo chart.
5. Allow WebRequest URLs for Telegram if notifications are enabled.

## Safety

- Dashboard emergency stop and Telegram `/stop` both set `emergency_stop: true`.
- Do not enable Binance withdrawal permissions on bot API keys.
- Rotate credentials if they were shared in insecure chat.
