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
    QX[Quotex demo Playwright WS or CSV replay]
    BN[Binance Spot demo or testnet]
    EX[Exness MT5 EA separate process]
  end

  subgraph desk [Sentinel Desk]
    MS[MarketSentinel regime and session]
    SC[SignalCouncil RSI EMA BB MTF votes]
    RW[RiskWarden limits careful mode]
    LLM[LLM Oracle veto only]
    CG[ConfidenceGate min confidence]
    EXA[ExecutorAgent place or dry-run]
    TW[TradeWatcher settle win or loss]
    LR[Learner update weights]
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
    DASH[Dashboard localhost 8787]
  end

  QX --> MS
  BN --> MS
  CFG --> desk
  SAFE --> RW
  IND --> SC
  LOG --> DASH
  EX --> IND
```

**Flow in short:** candles → regime + signal votes → risk / careful mode → confidence gate (+ optional LLM veto) → execute → settle → learn → dashboard / Telegram.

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

Open **http://127.0.0.1:8787**

### Terminal 2 — Sentinel Desk (recommended)

**Quotex dry-run** (CSV replay, no orders):

```bash
python -m agents.orchestrator --platform quotex \
  --replay data/sample_eurusd_1m.csv
```

**Binance dry-run** (demo / testnet feed, no orders unless you enable demo trading):

```bash
python -m agents.orchestrator --platform binance
```

**Quotex demo orders** (still not real money — keep `allow_live_trading: false`, set `trading_enabled: true` in `config/shared.yaml`):

```bash
python -m agents.orchestrator --platform quotex --live-demo
```

### Exness EA (MT5)

1. Log into MT5 **demo** account.
2. Copy `exness/*.mq5` + `exness/*.mqh` into MT5 Experts; copy `data/news_calendar.csv` into `MQL5/Files/`.
3. Compile `RaflayExnessEA.mq5` and attach to EURUSD M15 **demo** only.

## Contract anchors

- Owner: Sara Farooq (RAFLAY / DELOVINA)
- Deadline: **20 January 2027, before 12:00**
- Quotex acceptance: accuracy **> 95%** under [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md)
