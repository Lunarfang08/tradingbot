# Contabo VM deployment plan (Quotex + Binance + Exness)

Keep `allow_live_trading: false` until the Project Owner authorizes live. Use Quotex demo, Exness MT5 demo, and Binance demo/testnet only.

This is the decided full-stack plan: **one Contabo Windows VM** that runs the same three platforms as a local Mac session.

- Quotex needs a real Chrome window (CDP on port `9222`).
- Binance needs Python and demo API keys.
- Exness needs **native MetaTrader 5**. Wine/Linux is unsupported for the EA.

One Windows box is required because MT5 will not run reliably on Linux in this project.

---

## Exact plan to buy

| Item | Choose this |
|------|-------------|
| Provider | **Contabo** |
| Plan | **Cloud VPS 4** |
| CPU | **4 vCPU** |
| RAM | **8 GB** |
| Disk | **100 GB SSD** |
| Port | **200 Mbit/s** |
| Traffic | Unlimited (fair use) |
| Snapshot | 1 included |
| OS | **Windows Server 2022** (2025 is also fine) |
| Access | **RDP** (Remote Desktop — like a remote Windows PC) |
| Management | Unmanaged (you install Chrome, Python, MT5, and the repo) |
| License | Contabo Windows Server licence (you cannot bring your own) |
| Region | Closest Contabo location to the client's **Exness MT5 server** |

Buy here: [Contabo Windows VPS](https://contabo.com/en-us/windows-servers-vps/)

### Why this size

8 GB is the working size for this stack. Windows, Chrome, MT5, two Python desks, the dashboard, and the Exness bridge typically sit around 5–8 GB together.

| Process | Approx RAM |
|---------|------------|
| Windows Server | 2.0–3.0 GB |
| Chrome (Quotex + CDP) | 1.5–3.0 GB |
| MT5 + EA | 0.5–1.5 GB |
| Quotex desk | 0.3–0.8 GB |
| Binance desk | 0.2–0.5 GB |
| Dashboard + Exness bridge | 0.2–0.5 GB |

If Chrome and MT5 start swapping, upgrade in the Contabo panel to **Cloud VPS 6** (6 vCPU / 12 GB RAM).

### Price (confirm in the cart)

Contabo's card price is the **server**. Windows adds a monthly licence. As of December 2026, Cloud VPS 4 Windows is about **€16–18 / month including VAT** on a 24-month term, and a bit higher on a 1-month term. Other regions add a small surcharge. **Pay only after the order page shows the Windows total.**

### Do not buy these instead

| Plan | Why it fails this bot |
|------|------------------------|
| Linux / Ubuntu | No native MT5 for Exness |
| 2–4 GB Windows | Chrome + MT5 + desks run out of RAM |
| macOS cloud | Unnecessary cost; Windows is the supported host |
| Headless-only VPS with no RDP desktop | Quotex needs a visible Chrome DEMO login |

---

## What runs on the VM

| Role | What you start | Notes |
|------|----------------|-------|
| Dashboard | `python -m dashboard.app` | Open `http://127.0.0.1:8787` on the VM |
| Quotex Chrome | Dashboard **Start** on Quotex Chrome, or `python scripts/start_quotex_chrome.py` | Sign in to **DEMO**, open `/en/demo-trade` |
| Quotex bot | Dashboard **Start** on Quotex bot | Attaches to Chrome on `127.0.0.1:9222` |
| Binance bot | Dashboard **Start** on Binance bot | Demo API keys from `.env` |
| Exness bridge | Dashboard **Start** on Exness bridge | Copies MT5 status into the dashboard |
| Exness EA | MT5 with Algo Trading ON | Attach `RaflayExnessEA` to a demo chart |

The dashboard Start buttons use the same Python Chrome launcher and Windows process control as Mac (`shared/desk_controls.py`).

Chrome CDP stays `http://127.0.0.1:9222`. The Chrome profile lives under the repo (`logs/quotex_cdp_chrome`).

---

## Order checklist

1. Contabo → **Cloud VPS 4** → **Windows Server 2022**.
2. Pick the region nearest the Exness server name shown in MT5.
3. Set a strong Administrator password. Save IP + RDP login in a private note.
4. Optional: Auto Backup add-on.
5. Confirm the cart includes the **Windows licence**.
6. Connect with Microsoft Remote Desktop using the IP Contabo emails you.

---

## One-time setup on the VM (PowerShell)

Install **Google Chrome**, **Python 3.11**, **Git**, and **MetaTrader 5**.

```powershell
cd C:\tradingbot
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

Then:

1. Copy `.env` from `.env.example`. Fill **this client's** demo keys only. Never commit `.env`.
2. Keep `allow_live_trading: false` in `config/shared.yaml`.
3. Log into Exness **demo** in MT5 (`EXNESS_MT5_LOGIN` + server name).
4. Copy `exness/*.mq5` and `exness/*.mqh` into `MQL5/Experts`.
5. Copy `data/news_calendar.csv` to `MQL5/Files/news_calendar.csv`.
6. Compile `RaflayExnessEA.mq5`. Attach it to a demo chart for a selected symbol (for example `EURUSDm`). Turn **Algo Trading** ON.
7. Print the runbook: `.\scripts\start_full_stack.ps1`

Do not use `scripts/setup_exness_mt5.sh` on Contabo. That script is Wine/Linux only.

### Firewall

- Allow RDP only from your IP when you can.
- Keep the dashboard on `127.0.0.1:8787`. Do not publish port `8787` to the internet.
- Binance API keys: spot trade allowed, **withdrawals off**.

---

## Everyday run from the dashboard

On the VM, open PowerShell:

```powershell
cd C:\tradingbot
.\.venv\Scripts\Activate.ps1
python -m dashboard.app
```

Then in Chrome on the VM open **http://127.0.0.1:8787** and:

1. **Start** Quotex Chrome.
2. In that Chrome window, sign in to Quotex **DEMO** and open the demo trade page.
3. **Start** Quotex bot.
4. **Start** Binance bot (demo keys must already be in `.env`).
5. Open MT5, confirm the EA is on the chart and Algo Trading is ON.
6. **Start** Exness bridge.
7. Turn **Trading enabled** on only when you want demo entries.

Leave the dedicated Quotex Chrome window open. Leave MT5 open.

### RDP / 24×7

Closing Remote Desktop can stop Chrome and MT5. Keep a disconnected session alive, or use auto-logon plus startup tasks. After you disconnect, confirm CDP `:9222` and MT5 are still running.

---

## Terminal backup (same VM)

```powershell
.\.venv\Scripts\Activate.ps1
python -m dashboard.app
.\scripts\start_quotex_chrome.ps1
# Sign in to Quotex DEMO in that Chrome, open /en/demo-trade
python -m agents.orchestrator --platform quotex
python -m agents.orchestrator --platform binance
python scripts\exness_status_bridge.py
```

---

## macOS (local development)

The same repo runs on a Mac for development. Exness MT5 still needs Windows for a supported EA session.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
python -m dashboard.app
```

Then use the dashboard Start buttons, or:

```bash
python scripts/start_quotex_chrome.py
python -m agents.orchestrator --platform quotex
python -m agents.orchestrator --platform binance
```

`config/quotex.yaml` uses a repo-relative Chrome profile path, so Mac and Contabo share one config.

---

## Linux VPS

Use Linux only if the client will run **Quotex + Binance + dashboard** and will **not** run Exness on that machine. For the decided three-platform stack, use the Contabo Windows plan above.

---

## Safety

- Dashboard **Emergency stop** and Telegram `/stop` both halt new trades.
- Do not enable Binance withdrawal permissions on bot API keys.
- One VM + one `.env` per client. Never reuse another person's secrets.
- Real-money trading stays locked by `allow_live_trading: false`.
