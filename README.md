# RAFLAY / DELOVINA Trading Bots

Quotex (binary), Exness (MT5), and Binance Spot bots + a local monitoring dashboard.

## Safety (read this)

- **Demo / testnet only** until you explicitly say live is allowed.
- `config/shared.yaml` → `allow_live_trading: false` (hard lock)
- Quotex → `account_mode: demo`, `dry_run: true`
- Binance → `use_testnet: true`
- `trading_enabled: false` (no live order placement until you flip it for **demo**)

Real/live mode is blocked in code. Do not change `allow_live_trading` until the Project Owner authorizes it.

## Docs

| Doc | Purpose |
|-----|---------|
| [docs/SCOPE.md](docs/SCOPE.md) | Platforms / phases |
| [docs/STRATEGY.md](docs/STRATEGY.md) | RSI + EMA rules |
| [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md) | >95% acceptance |
| [docs/ACCESS_CHECKLIST.md](docs/ACCESS_CHECKLIST.md) | Credentials status |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Build architecture |

## One-time setup

```bash
cd tradingbot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Credentials are already in local `.env` (never commit that file).

Still needed later: **Exness MT5 server name** in `.env` → `EXNESS_MT5_SERVER=...`

## Sentinel Desk (multi-agent) — recommended

Hybrid desk: MarketSentinel + SignalCouncil + RiskWarden + ConfidenceGate + veto-only LLM Oracle + Executor + TradeWatcher + Learner (online after each trade + offline `--learn`). After losses, careful mode raises the confidence bar, cuts stake, and pauses briefly.

```bash
source .venv/bin/activate

# Dashboard
python -m dashboard.app
# → http://127.0.0.1:8787  (see "Sentinel Desk" panel)

# Quotex demo desk on replay CSV (dry-run, no real orders)
python -m agents.orchestrator --platform quotex \
  --replay data/sample_eurusd_1m.csv --once

# Continuous dry loop
python -m agents.orchestrator --platform quotex \
  --replay data/sample_eurusd_1m.csv

# Binance TESTNET desk (dry-run)
python -m agents.orchestrator --platform binance --once

# Calibrate min_confidence + Stage A report
python scripts/calibrate_sentinel.py --csv data/sample_eurusd_1m.csv --write-weights

# Offline learner (full recompute; online learning also runs during trading)
python -m agents.orchestrator --platform quotex --learn
```

Optional LLM veto (does **not** force trades): set `LLM_PROVIDER=groq` and `GROQ_API_KEY=...` in `.env`.

Demo orders later (still not real money): set `trading_enabled: true` in `config/shared.yaml`, then:

```bash
python -m agents.orchestrator --platform quotex --live-demo
```

`allow_live_trading` stays **false** until you explicitly authorize live.

## How to start (legacy single-bot)

Open **two terminals** from the project folder.

### Terminal 1 — Dashboard (monitor P/L, loss, modes)

```bash
cd tradingbot
source .venv/bin/activate
python -m dashboard.app
```

Open: **http://127.0.0.1:8787**

Shows net P/L, total loss, win rate, recent trades, Sentinel Desk votes, and safety locks.

### Terminal 2 — Quotex bot (demo, dry-run by default)

```bash
cd tradingbot
source .venv/bin/activate

# Safe signal test (no browser, no orders)
python quotex/main.py --skip-browser --once \
  --candles-csv data/sample_eurusd_1m.csv --candles-asset EURUSD

# Open Quotex demo login in Playwright (still dry-run — logs only)
python quotex/main.py --once --candles-csv data/sample_eurusd_1m.csv
```

### Optional checks

```bash
source .venv/bin/activate
pytest -q
python scripts/verify_binance_testnet.py
python binance/main.py --once          # Binance TESTNET dry-run
python quotex/backtest.py --csv data/sample_eurusd_1m.csv --asset EURUSD
```

### Exness EA

1. Log into MT5 **demo** account `474791783` (add server name when you have it).
2. Copy `exness/*.mq5` + `exness/*.mqh` into MT5 `Experts`.
3. Compile `RaflayExnessEA.mq5` and attach to EURUSD M15 **demo** chart only.

## Enabling demo orders later (still NOT real)

Only when you ask:

1. Keep `allow_live_trading: false`
2. Set `trading_enabled: true` in `config/shared.yaml`
3. Set `dry_run: false` in `config/quotex.yaml` **or** run with `--live-orders --force-enable`

That places **demo** trades only. Real remains blocked.

## Contract anchors

- Owner: Sara Farooq (RAFLAY / DELOVINA)
- Deadline: **20 January 2027, before 12:00**
- Quotex acceptance: accuracy **> 95%** under `docs/ACCURACY_PROTOCOL.md`






How to start
Terminal 1 — Dashboard


cd tradingbot
source .venv/bin/activate
python -m dashboard.app
Open: http://127.0.0.1:8787

Terminal 2 — Quotex (safe dry-run)


cd tradingbot
source .venv/bin/activate
python quotex/main.py --skip-browser --once \
  --candles-csv data/sample_eurusd_1m.csv --candles-asset EURUSD
Optional — Binance testnet dry-run


python binance/main.py --once
No real trades will run unless you change allow_live_trading and tell me to enable live.