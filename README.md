# RAFLAY / DELOVINA Trading Bots

Quotex (binary), Exness (MT5), and Binance Spot bots + a local monitoring dashboard.

## Safety (read this)

- **Demo / testnet only** until the Project Owner authorizes live.
- `config/shared.yaml` → `allow_live_trading: false` (hard lock — never flip without authorization)
- Quotex → `account_mode: demo`
- Binance → demo / testnet keys only
- Set `trading_enabled: true` only when you intentionally want **demo** order placement

## Architecture

Primary path is the **Sentinel Desk** (`agents/orchestrator.py`): math agents vote, an optional LLM may only veto, then risk gates decide whether Executor places a demo/testnet order. Settlement feeds the ledger, learner, and dashboard.

```mermaid
flowchart TB
  subgraph inputs [Market inputs]
    QX[Quotex CDP Chrome + WS or DOM fallback]
    BN[Binance Spot demo API]
    EX[Exness MT5 EA separate process]
  end

  subgraph desk [Sentinel Desk]
    MS[MarketSentinel regime and session]
    SC[SignalCouncil RSI EMA BB MTF votes]
    RW[RiskWarden payout cooldown careful]
    LLM[LLM Oracle veto only]
    CG[ConfidenceGate min confidence]
    EXA[ExecutorAgent place or dry-run]
    TW[TradeWatcher settle win or loss]
    LR[Learner settled win loss only]
    MS --> SC --> RW
    SC --> LLM
    RW --> CG
    LLM --> CG
    CG -->|approved| EXA
    CG -->|rejected| LOG
    EXA --> TW
    TW --> LR
    TW --> LOG[Ledger logs Telegram]
  end

  subgraph shared [Shared layer]
    CFG[config YAML + .env]
    SAFE[Safety locks emergency stop]
    IND[Indicators signals risk]
    DASH[Dashboard health strip localhost 8787]
    STATUS[scripts/desk_status.py]
  end

  QX --> MS
  BN --> MS
  CFG --> desk
  SAFE --> RW
  IND --> SC
  LOG --> DASH
  LOG --> STATUS
  EX --> IND
```

**Flow in short:** candles → regime + signal votes → risk / careful mode → confidence gate (+ optional LLM veto) → execute → settle → learn → dashboard / Telegram.

### Reliability (Phase 1)

| Area | Behavior |
|------|----------|
| **Quotex place** | Stake must set + verify; entry price required; active chart must match wanted asset; click confirmed before ledger open |
| **Quotex feed** | After CDP attach: Playwright WS + CDP `Network.webSocketFrameReceived` + soft page refresh so frames are not missed |
| **Quotex settle** | Match by deal id / direction / stake; history scrape; ~90s grace after expiry before `invalid` |
| **Binance ghosts** | Dry-run never inserts `open_trades`; `--live-demo` purges dry ghosts + reconciles vs balances; TP/SL failure aborts “healthy” entry |
| **Learner** | Online updates only on settled **win/loss** (never `invalid` / dry-run) |

### Accuracy gates (defaults)

- Quotex `min_confidence` floor ~**0.60**; asset cooldown **240s**; payout **≥ 80%** hard at place time
- Binance Spot stays **long-only**; confidence floor aligned in `config/agents.yaml` + `config/weights.yaml`
- Acceptance metric: settled win/loss only — see [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md)

Exness runs as an MT5 Expert Advisor (same RSI+EMA idea, own risk filters). Details: [docs/SENTINEL_DESK.md](docs/SENTINEL_DESK.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Docs

| Doc | Purpose |
|-----|---------|
| [docs/SCOPE.md](docs/SCOPE.md) | Platforms / phases |
| [docs/STRATEGY.md](docs/STRATEGY.md) | RSI + EMA rules |
| [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md) | >95% acceptance |
| [docs/ACCESS_CHECKLIST.md](docs/ACCESS_CHECKLIST.md) | Credentials status |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Build architecture |
| [docs/SENTINEL_DESK.md](docs/SENTINEL_DESK.md) | Agents detail |
| [docs/VPS.md](docs/VPS.md) | VPS notes |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common failures |

## One-time setup

```bash
cd tradingbot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Put secrets in local `.env` (never commit). Still needed later: `EXNESS_MT5_SERVER=...`.

## How to run

Open two terminals from the project folder. Always activate the venv first:

```bash
source .venv/bin/activate
```

### Terminal 1 — Dashboard

```bash
python -m dashboard.app
```

Open **http://127.0.0.1:8787** — health strip shows dry vs live, WS frames, settled accuracy, invalid rate, and alerts. API: `GET /api/health`.

One-command CLI status (no dashboard required):

```bash
python scripts/desk_status.py
python scripts/desk_status.py --platform quotex --json
```

### Terminal 2 — Sentinel Desk (recommended)

**Quotex dry-run** (CSV replay, no orders):

```bash
python -m agents.orchestrator --platform quotex \
  --replay data/sample_eurusd_1m.csv
```

**Binance dry-run** (scan / signal only — does **not** occupy `open_trades`):

```bash
python -m agents.orchestrator --platform binance
```

**Binance demo orders** (real demo API fills + TP/SL):

```bash
python -m agents.orchestrator --platform binance --live-demo
```

**Quotex demo orders** (CDP attach — preferred when Cloudflare/captcha blocks a fresh Playwright login):

```bash
# Terminal A — dedicated Chrome with remote debugging
bash scripts/start_quotex_chrome.sh
# Sign in to Quotex DEMO in that window, open /en/demo-trade

# Terminal B — desk attaches to CDP :9222
python -m agents.orchestrator --platform quotex --live-demo
```

Keep `allow_live_trading: false`. Set `trading_enabled: true` in `config/shared.yaml` only for intentional **demo** placement.

Optional WS calibration (redacted frames under `logs/quotex_ws/`):

```bash
python scripts/capture_quotex_ws.py --seconds 90
```

### Accuracy / evidence

```bash
# Stage A Quotex backtest → reports/quotex/stageA_*
python scripts/run_stage_a_quotex.py --csv data/eurusd_1m_stageA.csv --asset EURUSD

# Binance fee + slippage backtest → reports/binance/
python -m binance.backtest --csv data/btcusdt_15m_stageA.csv --symbol BTC/USDT

# Freeze configs before a Stage B demo window
python scripts/freeze_protocol_config.py --tag stageB_preflight
```

### Exness EA (MT5)

1. Log into MT5 **demo** account.
2. Copy `exness/*.mq5` + `exness/*.mqh` into MT5 Experts; copy `data/news_calendar.csv` into `MQL5/Files/`.
3. Compile `RaflayExnessEA.mq5` and attach to EURUSD M15 **demo** only.

## Contract anchors

- Owner: Sara Farooq (RAFLAY / DELOVINA)
- Deadline: **20 January 2027, before 12:00**
- Quotex acceptance: accuracy **> 95%** under [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md)
