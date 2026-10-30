# Concrete Implementation Architecture

**Status:** Sentinel Desk live (Quotex CDP + Binance demo); reliability/monitoring upgraded 2026-10-30  
**Date:** 2026-10-30 (originally 2026-10-22)  
**Depends on:** [SCOPE.md](SCOPE.md), [STRATEGY.md](STRATEGY.md), [ACCURACY_PROTOCOL.md](ACCURACY_PROTOCOL.md), [ACCESS_CHECKLIST.md](ACCESS_CHECKLIST.md), [SENTINEL_DESK.md](SENTINEL_DESK.md)

---

## 1. Goals

Build three separately configurable bots that share signal/risk/reporting patterns where sensible, deliver full source + config + docs, and produce reproducible test reports for Quotex acceptance (>95% under the accuracy protocol).

Primary runtime is the **Sentinel Desk** (`agents/orchestrator.py`) for Quotex and Binance. Exness remains an MT5 EA.

---

## 2. Repository layout

```text
tradingbot/
├── agents/               # Sentinel Desk multi-agent orchestrator
├── binance/              # Python Binance Spot bot (ccxt or official)
├── quotex/               # Playwright + CDP session, feed, executor
├── exness/               # MQL5 EA + optional Python helpers for reports
├── shared/               # Indicators, risk, ledger, stats, runtime_status, reports
├── dashboard/            # Local monitoring UI (+ /api/health)
├── config/               # Non-secret parameters (YAML / INI)
├── scripts/              # Stage A, desk_status, CDP Chrome, freeze config, WS capture
├── tests/                # Pytest suite
├── docs/                 # Scope, strategy, architecture, contracts
│   └── contracts/        # PDFs (agreement, requirements)
├── data/                 # Sample OHLCV (+ gitignored runtime data)
├── reports/              # Generated test outputs (gitignored content)
├── logs/                 # Runtime logs + ledger.db (gitignored content)
├── .env.example
├── requirements.txt
└── README.md
```

---

## 3. Shared Python package (`shared/`)

| Module | Responsibility |
|--------|----------------|
| `indicators.py` | RSI, EMA, Bollinger, candlestick helpers on OHLCV |
| `signals.py` | Apply STRATEGY.md bullish/bearish rules → CALL/PUT or BUY/SELL/FLAT |
| `risk.py` | Daily loss, trade count, consecutive losses, payout/spread gates, emergency stop |
| `telegram_notify.py` | Entry/exit/error/limit/daily summary messages |
| `logging_utils.py` | Structured trade log → CSV/JSON |
| `reporting.py` | Build `summary.json` / `summary.md` / `trades.csv` per accuracy protocol |
| `config_loader.py` | Load YAML + env; refuse to start if `trading_enabled` false unless override |

Design rule: Quotex and Binance import `shared`. Exness reimplements indicators in MQL5 but mirrors the same numeric defaults from `config/exness.ini`.

---

## 4. Quotex (`quotex/` + Sentinel Desk) — Phase A / P0

Preferred entrypoint: `python -m agents.orchestrator --platform quotex [--live-demo]`. Standalone `quotex/main.py` remains for simpler loops.

```mermaid
flowchart TD
  CFG[config/quotex.yaml + agents.yaml]
  DESK[agents/orchestrator]
  BR[QuotexSession CDP or Playwright]
  FEED[QuotexFeed WS + CDP frames + DOM]
  MD[MarketData candles payout asset assert]
  SIG[SignalCouncil + ConfidenceGate]
  RSK[RiskWarden payout cooldown]
  EX[Executor stake verify + CALL/PUT]
  TW[TradeWatcher settle match]
  LOG[Ledger + dashboard health]
  CFG --> DESK
  DESK --> BR
  BR --> FEED
  FEED --> MD
  MD --> SIG
  SIG --> RSK
  RSK -->|allowed| EX
  EX --> TW
  TW --> LOG
  RSK -->|blocked| LOG
```

### Components

| File | Role |
|------|------|
| `agents/orchestrator.py` | Desk loop; CDP soft-refresh; health/alerts in runtime status |
| `browser_session.py` | CDP attach to Chrome (`scripts/start_quotex_chrome.sh`) or launch; login keep-alive |
| `feed.py` | Playwright `websocket` + CDP `Network.webSocketFrameReceived`; DOM candle fallback; settlements queue |
| `market_data.py` | Asset tabs, payout %, price, `detect_active_asset` |
| `executor.py` | Verify stake, require entry, assert asset, confirm click, settle helpers |
| `backtest.py` / `scripts/run_stage_a_quotex.py` | Stage A offline accuracy report |

### Integration choice

- **Default for demo:** Attach to a manually signed-in Chrome via CDP (`session.connect_cdp`) — avoids captcha loops.  
- **Fallback:** Playwright Chromium / persistent profile.  
- Demo-only until Owner authorizes real.

### Place + settle truth (must hold)

1. Stake set **and** UI value verified, else abort  
2. Entry price present; active chart == wanted asset  
3. Do not mark `invalid` until expiry grace + history scrape complete  
4. Learner only on settled win/loss  

### Risk hooks (must run before every order)

1. `trading_enabled` and not `emergency_stop`  
2. Payout ≥ threshold (hard block when live + payout known)  
3. Daily loss / daily trades / consecutive losses  
4. Confidence floor + asset cooldown  
5. Martingale step ≤ max if enabled  

---

## 5. Binance Spot (`binance/` + Sentinel Desk) — Phase B / P1

Preferred entrypoint: `python -m agents.orchestrator --platform binance [--live-demo]`.

| File | Role |
|------|------|
| `agents/orchestrator.py` | Scan loop; purge dry-run ghosts on `--live-demo`; reconcile opens vs balances |
| `agents/executor_agent.py` | Market BUY + protective exits; refuse entry if exits mode=`none` |
| `agents/trade_watcher.py` | Settle via TP/SL order ids or price/timeout flatten |
| `exchange.py` | ccxt demo/testnet; rate-limit wrapper |
| `exits.py` | Stop / take-profit / OCO helpers |
| `backtest.py` | Fees + slippage per config |

**Ghost opens:** dry-run must not insert `open_trades`; `already_open` uses `exclude_dry_run=True`. Spot remains long-only.

Security: keys only from env; assert withdrawals not required; reconcile open orders after reconnect.

---

## 6. Exness EA (`exness/`) — Phase B / P1

| File | Role |
|------|------|
| `RaflayExnessEA.mq5` | OnTick/OnTimer: filters → signal → OrderSend with SL/TP |
| `Indicators.mqh` | RSI/EMA/BB alignment with STRATEGY.md |
| `Risk.mqh` | Lot from % risk and SL distance; daily loss; max positions |
| `Filters.mqh` | Spread, session, optional news calendar |
| `Notify.mqh` | Telegram WebRequest or MT5 push |

Testing: Strategy Tester ≥ 1 year EURUSD M15; then demo forward ≥ 14 days. Export HTML/CSV into `reports/exness/`.

---

## 7. Cross-cutting concerns

| Concern | Approach |
|---------|----------|
| Config | YAML/INI only for tunables; freeze via `scripts/freeze_protocol_config.py` for Stage B |
| Secrets | `.env` gitignored; `.env.example` committed |
| Duplicate orders | Idempotency key = symbol+bar_time+direction |
| Reconnect | Verify open positions/orders before new entries; Quotex feed `rebind(soft_refresh=True)` |
| Emergency stop | Shared flag + dashboard `/api/emergency-stop` |
| Monitoring | Dashboard health strip + `GET /api/health` + `scripts/desk_status.py` (feed, dry/live, invalid rate, settled accuracy, alerts) |
| Ledger | `shared/ledger.py` — accuracy on win/loss only; pending vs invalid surfaced separately |
| VPS | Document systemd/docker for Python bots; MT5 on Windows VPS for EA |

---

## 8. Implementation sequence (concrete)

### Phase A — Quotex (target: demo by mid-December 2026)

1. Scaffold `shared/` indicators + signals unit tests  
2. Implement Playwright session + dry-run executor (log-only)  
3. Wire risk manager + Telegram  
4. Live demo execution on Quotex demo  
5. Backtest harness + Stage A report  
6. Run Stage B forward test (≥14 days, ≥100 trades)  
7. Freeze config snapshot for acceptance package  

### Phase B — Exness + Binance (target: complete before 20 Jan 2027)

1. MQL5 EA with SL/TP + % risk + filters  
2. Strategy Tester backtest report  
3. Binance testnet Spot bot + backtest  
4. Demo/testnet forward tests ≥14 days  
5. Docs: install, config, strategy, troubleshooting, VPS  

### Handover package (20 Jan 2027)

- Full source for all three  
- Config templates + filled examples (secrets separate)  
- Accuracy/backtest/forward reports  
- Known limitations + third-party licence list  
- Bug-fix window start date (agree 1–3 months in writing)  

---

## 9. Tech stack summary

| Bot | Language | Integration |
|-----|----------|-------------|
| Quotex | Python 3.11+ | Playwright (default) |
| Binance | Python 3.11+ | ccxt or official REST |
| Exness | MQL5 | MT5 terminal / VPS |
| Shared notify | Telegram Bot API | HTTP |

Python deps: see `requirements.txt` (`playwright`, `pandas`, `numpy`, `pyyaml`, `python-dotenv`, `ccxt`, `fastapi`, `uvicorn`, `pytest`, …).

---

## 10. Definition of done (per bot)

- [x] Runs on demo/testnet with config-only tuning (Sentinel Desk)  
- [x] Risk limits halt trading as specified  
- [x] Telegram alerts for entry/exit/errors/limits  
- [x] Trade CSV + summary report generated  
- [x] README section: install, configure, run, troubleshoot  
- [ ] Quotex only: Stage B accuracy **> 95%** under ACCURACY_PROTOCOL.md (forward test still required)  

---

## 11. Current focus (post reliability upgrade)

1. Quotex Stage B ≥14 days / ≥100 settled with frozen config (`reports/protocol/`)  
2. Binance `--live-demo` ≥14 days with TP/SL verified  
3. Re-run Stage A on longer/real candle history aiming for >95% supporting gate  
4. Owner fills remaining `.env` from ACCESS_CHECKLIST.md  

No live trading until Project Owner written authorization.
