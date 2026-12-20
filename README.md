# RAFLAY / DELOVINA Trading Bots

This is the client guide for the three demo desks: **Quotex**, **Binance Spot**, and **Exness MT5**, plus the local dashboard.

You operate the bot from the dashboard in a browser. The dashboard starts each desk, shows health and trades, and lets you change how picky the bot is.

**Demo / testnet only** until the Project Owner authorizes live. Real money stays locked by `allow_live_trading: false` in `config/shared.yaml`.

---

## How the bot works (plain language)

Every few seconds the desk looks at the live price of each selected pair.

1. It waits about **5 minutes** after start so it has a price window.
2. It measures how far price has moved over the last **60 seconds**.
3. If the move is large enough, it treats that as a **mean-reversion** setup:
   - price **dropped** → Quotex CALL / Binance BUY / Exness BUY
   - price **rose** → Quotex PUT / Binance SELL wait-or-exit logic / Exness SELL
4. Extra safety checks run: payout, confidence, daily loss limit, one open trade, cooldown, demo-account check.
5. A qualifying setup can get one AI review. A strong veto skips the trade.
6. If everything passes and **Trading enabled** is on, the bot places a **demo** order.
7. The result is written to the ledger. The dashboard, History, and Telegram (if configured) show the outcome.

The bot can sit and scan with **no trades**. That is normal when the price has not moved enough, payout is low, or a safety check blocks the entry.

Profit is never guaranteed. Demo results are for testing.

---

## Open the dashboard

Start the dashboard on the same computer that runs the bots:

**Mac / Linux**

```bash
cd tradingbot-main
source .venv/bin/activate
python -m dashboard.app
```

**Windows Contabo**

```powershell
cd C:\tradingbot
.\.venv\Scripts\Activate.ps1
python -m dashboard.app
```

Then open **http://127.0.0.1:8787**

The page refreshes on its own. **Refresh** forces an update. **History** lists settled trades. **Chat** answers questions about P/L and trade counts. **Emergency stop** halts new trades immediately.

---

## Use the dashboard control panel

The top of the page is the control panel. A normal demo day is Start, Save, and Trading enabled.

### 1. Start the four services

| Button card | What Start does |
|-------------|-----------------|
| **Quotex Chrome** | Opens the dedicated Chrome window the Quotex bot attaches to |
| **Quotex bot** | Starts the Quotex demo desk. Chrome must already be logged into **DEMO** |
| **Binance bot** | Starts the Binance demo desk using demo API keys from `.env` |
| **Exness bridge** | Copies MT5 status and deals into this dashboard |

Correct Quotex order:

1. Start **Quotex Chrome**.
2. In that Chrome window, sign in to Quotex **DEMO** and open the demo trade page.
3. Start **Quotex bot**.

If Chrome is closed, Quotex cannot see prices or place demo clicks. Leave that Chrome window open.

Exness still needs MetaTrader 5 open on Windows, with `RaflayExnessEA` on the chart and **Algo Trading** ON. The dashboard **Exness bridge** Start button only syncs status; MT5 itself is started by you.

**Stop** on a card force-closes that process.

### 2. Choose pairs

- **Quotex currencies** — hold Ctrl (Windows) or Cmd (Mac) to select more than one. OTC pairs can trade on weekends.
- **Binance pairs** — spot pairs such as `BTC/USDT` and `ETH/USDT`.
- **Exness symbols** — the EA trades only if the MT5 chart symbol is in this list.

Click **Save** after each change.

### 3. Set the two thresholds

These are the two pickiness knobs on the dashboard.

#### Confidence threshold

**Confidence** is a score from **0.20 to 0.95**. It measures how strong the setup looks to the bot. It is a decision score.

- Default: **0.80**
- Higher number = fewer trades. The setup must look stronger before the bot will enter.
- Lower number = more trades. The bot accepts weaker setups.

One slider applies to Quotex, Binance, and Exness. Click **Save**. Running desks pick up the new value without a restart.

Example: at **0.80**, the bot waits for a high-scoring setup. At **0.50**, it will consider more setups, including weaker ones.

#### Price-move threshold (bps)

**bps** means **basis points**. It measures how far price moved, as a percent of price.

- **1 bp = 0.01%** of the price
- **100 bps = 1%**

The dashboard field is the **minimum move** the bot needs before it will even consider an entry. The bot looks at the last 60 seconds of price.

Defaults:

| Desk | Default move | Meaning |
|------|----------------|---------|
| Quotex | **3 bps** | About 0.03% |
| Binance | **8 bps** | About 0.08% |
| Exness | **8 bps** | About 0.08%, then Exness raises this further using the confidence setting |

Worked examples:

- EURUSD at **1.10000**. A **3 bp** Quotex move is `1.10000 × 0.0003 = 0.00033`. Price must travel about **3.3 pips** in 60 seconds.
- BTC at **100,000**. An **8 bp** Binance move is `100,000 × 0.0008 = 80`. Price must travel about **$80** in 60 seconds.
- Quotex OTC pairs (`EURUSD_OTC`, `GBPUSD_OTC`) use a smaller built-in floor of **0.15 bps**, because OTC ticks are tiny. Raising the Quotex bps box still makes the desk pickier.

**Higher bps = safer / fewer trades.** A 1 bp twitch is usually noise. The default asks for a clearer 60-second swing.

Allowed range on the dashboard: **0.05 to 50 bps**. Click **Save**.

Exness uses the same bps idea, then scales it by confidence:

`effective Exness move = bps × max(1, confidence / 0.50)`

At the default **8 bps** and **0.80** confidence, Exness needs about **12.8 bps** before it will signal.

After losses, the bot can raise a pair's move threshold a little. That is automatic. It does not change the number you saved; it only makes that pair wait for a slightly larger swing.

### 4. Trading enabled and emergency

- **Trading enabled** — allows new **demo** entries. Turn this on only when you intend the bots to place demo orders.
- **Emergency stop** (top right) — stops new trades now. Binance can flatten. Quotex stops clicking. Exness gets a stop flag.
- **Clear emergency** — removes the halt. You still need **Trading enabled** before new entries resume.

If a desk is running but **Trading enabled** is off, it can scan and show status with no new orders.

---

## What you should see after start

| Screen area | Healthy look |
|-------------|--------------|
| Service cards | Chrome, Quotex, Binance, Exness show **running** |
| Desk health | Recent heartbeat (“live” or a few seconds ago) |
| Quotex | Chrome attached, DEMO account, prices updating |
| Binance | Demo balance readable |
| Exness | Bridge running and MT5 EA heartbeat present |
| Totals / accuracy | Numbers fill in after settled wins and losses |

If a card stays **stopped**, click **Start** again and read the toast message at the top of the control panel.

`waiting_price_move` means the desk is alive and waiting for a large enough 60-second swing.

---

## Safety (read this)

- Demo / testnet only until the Project Owner authorizes live.
- `config/shared.yaml` → `allow_live_trading: false`
- Quotex → `account_mode: demo`
- Binance → demo / testnet keys only
- One open trade per platform in the default profile
- Daily settled loss limit **$5** on the Python desks
- Never put API keys, passwords, or `.env` in chat or git

---

## Contabo VM (full stack)

The decided host for a client who needs **Quotex + Binance + Exness together** is:

**Contabo Cloud VPS 4 + Windows Server 2022**

| Spec | Value |
|------|--------|
| CPU | 4 vCPU |
| RAM | **8 GB** |
| Disk | 100 GB SSD |
| Access | Remote Desktop (RDP) |

This size is required because one machine must run Windows, Quotex Chrome, two Python desks, the dashboard, and MetaTrader 5.

Linux cannot host the Exness EA in this project. A 4 GB Windows box is too small for Chrome and MT5 together.

Full order steps, setup, and daily run: **[docs/VPS.md](docs/VPS.md)**

On that VM you install Chrome, Python 3.11, Git, and MT5, then run the dashboard and use the Start buttons above.

---

## First-time install

Account signup help: [docs/CREDENTIALS_SETUP_GUIDE.md](docs/CREDENTIALS_SETUP_GUIDE.md)

**Mac / Linux**

```bash
cd tradingbot-main
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

**Windows Contabo**

```powershell
cd C:\tradingbot
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

Copy `.env.example` to `.env` and fill this client's secrets. Never commit `.env`.

Needed values:

- Quotex demo email / password (you type these in the dedicated Chrome window)
- Binance demo API key and secret
- Exness MT5 demo login, password, and server
- Optional: Telegram bot token + chat id
- Optional: `OPENAI_API_KEY` if AI review is enabled

---

## Terminal start (if you prefer commands)

Activate the venv first. Use a separate terminal for each long-running process.

**Dashboard**

```bash
python -m dashboard.app
```

**Quotex Chrome, then Quotex bot**

```bash
python scripts/start_quotex_chrome.py
# Sign in to Quotex DEMO, open /en/demo-trade
python -m agents.orchestrator --platform quotex
```

Windows: `.\scripts\start_quotex_chrome.ps1`

**Binance bot**

```bash
python -m agents.orchestrator --platform binance
```

A normal start places **demo** orders when trading is enabled. `--dry-run` scans with no orders.

**Exness (Windows)**

1. Log in to the Exness **MT5 demo** account.
2. Copy `exness/*.mq5` and `exness/*.mqh` into MT5 Experts and compile `RaflayExnessEA.mq5`.
3. Attach the EA to the chart symbol you selected on the dashboard.
4. Load `config/exness.ini` inputs if you use the preset. The EA trades the chart symbol.
5. Enable Algo Trading. Confirm the Experts tab shows a successful demo init.
6. Start the dashboard **Exness bridge** so deals appear in the UI.

---

## Default trade sizes and limits

| Desk | Demo size | Other defaults |
|------|-----------|----------------|
| Quotex | **$1** stake, 1-minute expiry | Payout at least **85%** before a click |
| Binance | about **12 USDT** | Long-only spot; TP/SL and a short max hold |
| Exness | EA risk settings in `config/exness.ini` | One position; session and news filters |

---

## If something fails

| What you see | What to do |
|--------------|------------|
| Dashboard will not open | Start `python -m dashboard.app` and use `http://127.0.0.1:8787` on that same machine |
| Quotex bot will not start | Start Quotex Chrome first, then log into DEMO |
| Quotex page says live account | Switch that Chrome window to **DEMO**. The bot refuses live clicks |
| Binance start fails | Check demo keys in `.env` and `config/binance.yaml` |
| No trades for a long time | Read `waiting_price_move`. Price may not have moved the saved bps yet. Check Trading enabled |
| Exness missing on dashboard | MT5 + EA + Algo Trading, then Start Exness bridge |
| Emergency pill is ON | Click **Clear emergency**, then turn Trading enabled back on if you want demo entries |

More fixes: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)

Status without the dashboard:

```bash
python scripts/desk_status.py
python scripts/desk_status.py --platform quotex --json
```

---

## Docs

| Doc | Purpose |
|-----|---------|
| [docs/VPS.md](docs/VPS.md) | Contabo Cloud VPS 4 Windows plan and setup |
| [docs/CREDENTIALS_SETUP_GUIDE.md](docs/CREDENTIALS_SETUP_GUIDE.md) | Accounts and keys for non-technical users |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common failures |
| [docs/SCOPE.md](docs/SCOPE.md) | Platforms / phases |
| [docs/STRATEGY.md](docs/STRATEGY.md) | RSI + EMA rules (council route) |
| [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md) | >95% acceptance |
| [docs/ACCESS_CHECKLIST.md](docs/ACCESS_CHECKLIST.md) | Credentials status |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Build architecture |
| [docs/SENTINEL_DESK.md](docs/SENTINEL_DESK.md) | Agents detail |

---

## Contract anchors

- Owner: Sara Farooq (RAFLAY / DELOVINA)
- Deadline: **20 January 2027, before 12:00**
- Quotex acceptance: accuracy **> 95%** under [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md)

---

## Architecture (technical)

The **Sentinel Desk** (`agents/orchestrator.py`) runs the Quotex and Binance demo agents. Exness runs as an MT5 Expert Advisor. The dashboard talks to the same ledger, heartbeat files, and operator controls.

```mermaid
flowchart TB
  subgraph inputs [Market inputs]
    QX[Quotex CDP Chrome]
    BN[Binance Spot demo API]
    EX[Exness MT5 EA]
  end

  subgraph desk [Sentinel Desk]
    MOVE[60s price move in bps]
    GATE[Move + confidence + risk gates]
    LLM[Optional LLM review]
    EXA[Demo executor]
    TW[Settlement watcher]
    MOVE --> GATE --> LLM --> EXA --> TW
  end

  subgraph ui [Operator]
    DASH[Dashboard localhost 8787]
  end

  QX --> MOVE
  BN --> MOVE
  EX --> DASH
  TW --> DASH
```

---

## Operator notes for validation runs

These commands are for a developer or owner running a counted demo test. A client using the dashboard does not need them.

```bash
TELEGRAM_ENABLED=false python -m agents.orchestrator --platform quotex --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200
TELEGRAM_ENABLED=false python -m agents.orchestrator --platform binance --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200
```

`--execute-demo` is a short operator-directed order check. It bypasses strategy selection. Reports go to `reports/demo_execution/`.

Daily logs: `logs/bot_quotex_YYYYMMDD.log`, `logs/bot_binance_YYYYMMDD.log`. Ledger: `logs/ledger.db`.

Keep `allow_live_trading: false`. Demo validation measures execution and settlement. Profit remains unproven until a real-money review.
