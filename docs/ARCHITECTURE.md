# Concrete Implementation Architecture

**Status:** Ready for coding (Phase A starts with Quotex)  
**Date:** 2026-10-22  
**Depends on:** [SCOPE.md](SCOPE.md), [STRATEGY.md](STRATEGY.md), [ACCURACY_PROTOCOL.md](ACCURACY_PROTOCOL.md), [ACCESS_CHECKLIST.md](ACCESS_CHECKLIST.md)

---

## 1. Goals

Build three separately configurable bots that share signal/risk/reporting patterns where sensible, deliver full source + config + docs, and produce reproducible test reports for Quotex acceptance (>95% under the accuracy protocol).

---

## 2. Repository layout

```text
tradingbot/
├── agents/               # Sentinel Desk multi-agent orchestrator
├── binance/              # Python Binance Spot bot (ccxt or official)
├── quotex/               # Python Quotex bot (Playwright primary)
├── exness/               # MQL5 EA + optional Python helpers for reports
├── shared/               # Python: indicators, risk, telegram, logging, reports
├── dashboard/            # Local monitoring UI
├── config/               # Non-secret parameters (YAML / INI)
├── scripts/              # Calibration, smoke tests, helpers
├── tests/                # Pytest suite
├── docs/                 # Scope, strategy, architecture, contracts
│   └── contracts/        # PDFs (agreement, requirements)
├── data/                 # Sample OHLCV (+ gitignored runtime data)
├── reports/              # Generated test outputs (gitignored content)
├── logs/                 # Runtime logs (gitignored content)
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

## 4. Quotex bot (`quotex/`) — Phase A / P0

```mermaid
flowchart TD
  CFG[config/quotex.yaml + .env]
  RUN[quotex/main.py]
  BR[BrowserSession Playwright]
  MD[MarketData candles + payout]
  SIG[shared.signals]
  RSK[shared.risk]
  EX[TradeExecutor CALL/PUT]
  LOG[shared.logging + telegram]
  CFG --> RUN
  RUN --> BR
  BR --> MD
  MD --> SIG
  SIG --> RSK
  RSK -->|allowed| EX
  EX --> LOG
  RSK -->|blocked| LOG
```

### Components

| File | Role |
|------|------|
| `main.py` | Loop: reconnect → poll candles → signal → risk → execute → log |
| `browser_session.py` | Login, session keep-alive, reconnect (no security bypass) |
| `market_data.py` | Read asset list, payout %, OHLC for selected TF |
| `executor.py` | Place CALL/PUT with stake/expiry; read result at expiry |
| `martingale.py` | Optional recovery legs, hard-capped at 3 |
| `backtest.py` | Offline candle replay for Stage A accuracy report |

### Integration choice

- **Default:** Playwright browser automation (more controllable for demo UI).  
- **Optional:** Unofficial library behind the same interface (`integration` in config).  
- Document TOS/ban risk in README; demo-only until Owner authorizes real.

### Risk hooks (must run before every order)

1. `trading_enabled` and not `emergency_stop`  
2. Payout ≥ threshold  
3. Daily loss / daily trades / consecutive losses  
4. Martingale step ≤ max if enabled  

---

## 5. Binance Spot bot (`binance/`) — Phase B / P1

| File | Role |
|------|------|
| `main.py` | Poll klines → signal → size → order → manage SL/TP |
| `exchange.py` | ccxt or `python-binance`; testnet flag; rate-limit wrapper |
| `portfolio.py` | Free balance, open positions, duplicate-order guard |
| `exits.py` | Stop / take-profit / optional trailing |
| `backtest.py` | Fees + slippage per config |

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
| Config | YAML/INI only for tunables; no recompile for Quotex/Binance params |
| Secrets | `.env` gitignored; `.env.example` committed |
| Duplicate orders | Idempotency key = symbol+bar_time+direction |
| Reconnect | Verify open positions/orders before new entries |
| Emergency stop | Shared flag + Telegram `/stop` command (Phase A+) |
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

Suggested Python deps (to add when coding starts): `playwright`, `pandas`, `numpy`, `pyyaml`, `python-dotenv`, `ccxt`, `httpx`, `pytest`.

---

## 10. Definition of done (per bot)

- [ ] Runs on demo/testnet with config-only tuning  
- [ ] Risk limits halt trading as specified  
- [ ] Telegram alerts for entry/exit/errors/limits  
- [ ] Trade CSV + summary report generated  
- [ ] README section: install, configure, run, troubleshoot  
- [ ] Quotex only: Stage B accuracy **> 95%** under ACCURACY_PROTOCOL.md  

---

## 11. Immediate next coding tasks (after this intake)

1. Add `requirements.txt` + `shared/` indicator/signal modules with pytest  
2. Implement Quotex Playwright dry-run loop  
3. Owner fills `.env` from ACCESS_CHECKLIST.md  

No live trading until Project Owner written authorization.
