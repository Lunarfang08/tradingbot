# RAFLAY / DELOVINA Trading Bots

Quotex (binary), Exness (MT5), and Binance Spot bots + a local monitoring dashboard.

## Safety (read this)

- **Demo / testnet only** until the Project Owner authorizes live.
- `config/shared.yaml` → `allow_live_trading: false` (hard lock — never flip without authorization)
- Quotex → `account_mode: demo`
- Binance → demo / testnet keys only
- Set `trading_enabled: true` only when you intentionally want **demo** order placement

## Architecture

The **Sentinel Desk** (`agents/orchestrator.py`) runs a demo agent with bounded LLM reviews and settlement feedback by default. Forward validation (`--demo-target`) uses the rule council, an advisory Quotex LLM predictor, and LLM review. Both routes use the same demo executor, settlement watcher, ledger, and dashboard.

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

- Quotex `min_confidence` floor **0.80**; asset cooldown **240s**; payout **≥ 85%** hard at place time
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

**macOS / Linux**

```bash
cd tradingbot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

**Windows (Contabo VPS)** — same repo; use PowerShell:

```powershell
cd C:\tradingbot
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

Put secrets in local `.env` (never commit). Still needed later: `EXNESS_MT5_SERVER=...`.

Full Contabo + dual OS notes: [docs/VPS.md](docs/VPS.md).

## How to run

Open two terminals from the project folder. Always activate the venv first:

```bash
source .venv/bin/activate          # macOS / Linux
# .\.venv\Scripts\Activate.ps1    # Windows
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

A normal start places **demo** orders. Real money stays locked (`allow_live_trading: false`). Pass `--dry-run` or `--replay` to analyse without sending orders. `--live-demo` is still accepted and means the same as the default.

**Binance demo orders** (demo API fills + TP/SL). Startup fails immediately if the demo keys cannot read a balance:

```bash
python -m agents.orchestrator --platform binance
```

**Binance scan only** (no orders):

```bash
python -m agents.orchestrator --platform binance --dry-run
```

**Quotex dry-run** (CSV replay, no orders):

```bash
python -m agents.orchestrator --platform quotex \
  --replay data/sample_eurusd_1m.csv
```

**Quotex demo orders** (CDP attach — preferred when Cloudflare/captcha blocks a fresh Playwright login). Startup fails immediately if Chrome is not listening on port 9222. If the open page is a live account, the desk opens the demo trade page once and still refuses to click while the UI says live:

```bash
# Terminal A — dedicated Chrome with remote debugging (Mac/Linux)
bash scripts/start_quotex_chrome.sh
# Windows Contabo (PowerShell):
#   .\scripts\start_quotex_chrome.ps1
# Or on any OS:
#   python scripts/start_quotex_chrome.py
# Sign in to Quotex DEMO in that window, open /en/demo-trade

# Terminal B — desk attaches to CDP :9222
python -m agents.orchestrator --platform quotex
```

Keep `allow_live_trading: false`. Set `trading_enabled: true` in `config/shared.yaml` only for intentional **demo** placement. The default demo logs the warmup countdown and reports `waiting_price_move` when successive prices are equal.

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

1. Log in to the Exness **MT5 demo** account and confirm a successful authorization in the MT5 Journal.
2. Copy `exness/*.mq5` and `exness/*.mqh` into MT5 Experts and compile `RaflayExnessEA.mq5`. The Linux installer is `bash scripts/setup_exness_mt5.sh`.
3. Save `config/exness.ini` as `RaflayExnessDemo.set`. Attach the EA to `EURUSDm` M15 and load the preset from the EA's **Inputs** tab. The EA trades the chart's symbol.
4. Enable Algo Trading in MT5 and confirm the Experts tab logs `RaflayExnessEA 1.12 demo init` with `connected=1`. A confirmed demo fill appears as `Exness demo ENTRY` with its deal ID.

The preset uses 1% equity risk per trade, one position and a 2:1 target-to-stop distance. It permits entries from 07:00 to 21:00 server time. The CSV news filter needs a current calendar in `MQL5/Files/`. The entries bundled in `data/news_calendar.csv` are examples.

## Contract anchors

- Owner: Sara Farooq (RAFLAY / DELOVINA)
- Deadline: **20 January 2027, before 12:00**
- Quotex acceptance: accuracy **> 95%** under [docs/ACCURACY_PROTOCOL.md](docs/ACCURACY_PROTOCOL.md)

## OpenAI demo testing

Set `OPENAI_API_KEY` locally in `.env`, `LLM_PROVIDER=openai`, and
`OPENAI_MODEL=gpt-6.2-sol`. Restart running desks after changes.
GPT-6.2 Sol is the selected model; low reasoning effort bounds
latency/cost. It costs more per token than the previous mini model. Set
`OPENAI_MODEL=gpt-4.1-mini` to prefer economy. API credits pay for model
calls separately from broker demo funds.

In forward validation, the advisory predictor contributes to Quotex directions from closed 1-minute
candles, computed features, rule votes and bounded untrusted news. Binance
entries come from the rule council. The veto oracle reviews eligible setups
on both platforms. Risk/confidence/payout gates run before the demo executor;
blocked market/risk conditions skip the paid predictor, and the oracle only
reviews setups that meet the effective confidence floor. A failed predictor
stands aside. A failed oracle abstains; `llm.require_review: true` blocks the entry
until a usable review is available. Real-money trading remains locked by `allow_live_trading: false`.

Token controls:

- Compact prompts and JSON; no growing conversation history or full candle dumps.
- News context capped at 1,200 characters; explanations requested at 12 words.
- One cached prediction per asset/closed candle per process. Oracle results
  reuse identical model inputs for up to 15 minutes, including the candle
  identity, with a bounded 200-entry cache. Changed regime/votes produce a new call.
- Both agents back off on rate limits. No automatic OpenAI retries/fallback billing.
- `max_completion_tokens: 1024` per agent caps reasoning plus response tokens;
  incomplete/refused responses cannot become usable LLM decisions.
- Stable developer instructions precede dynamic data, allowing automatic OpenAI
  prefix caching when eligible. Short prefixes below the model's cache minimum
  may report zero cached tokens; prompts are not padded to manufacture cache hits.
- `logs/llm_usage.jsonl` records actual input, output, reasoning and cached token
  counts plus latency, without keys or prompt contents. Local cache hits make no
  API call and add no usage row. Cache savings are measured, not guaranteed.

`logs/llm_shadow.jsonl` records predictor outcomes/errors. Desk decisions keep
veto reasons. Use `--live-demo` only when intentionally placing demo orders.
A more capable model does not establish trading accuracy or profitability.

## Monitored demo validation (small-stake test)

The current small-stake test profile requires confidence >= 0.45 on both
platforms and the Quotex predictor. This is a decision score, not a win-rate estimate. Online
learning stays frozen, so it cannot quietly lower the validation floor.
Independent Binance trend entries are disabled by `entries_enabled: false`;
existing trend positions still receive exit management.

Use a single instance per platform; do not start a second desk beside an
existing validator. From the project directory, with the virtualenv active:

```bash
TELEGRAM_ENABLED=false python -m agents.orchestrator --platform quotex --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200
TELEGRAM_ENABLED=false python -m agents.orchestrator --platform binance --live-demo --demo-target 20 --entry-minutes 360 --max-llm-calls 200
```

Run those commands in separate terminals. Sign in to the dedicated Quotex
DEMO browser first. Keep the machine awake and connected. Each run writes
`reports/demo_validation/<platform>.json` with new entries, confirmed
settlements, invalids, open positions, realized **gross** P/L and LLM usage.
Historical trades and dry-run simulations do not count. API usage counters
include both desk processes sharing the usage log. After 20 entries, the
entry window, or the API-call cap, new entries stop and the watcher continues
until open positions drain. Missing qualifying setups are never replaced by
forced orders. A report only passes when `target_met` is true.

Binance TP/SL and timeout exits require a confirmed full sell fill. Failed,
unconfirmed or locked-balance exits remain pending instead of recording a
made-up win/loss. Accepted sell receipts are retained for reconciliation.
Protective-exit placement failures keep the filled entry visible, halt further
entries, and request immediate flattening through the watcher. Current P/L
reporting is gross of fees; this validation is not proof of profitability or
readiness for real-money production.

## Demo execution safeguards

Startup now refuses missing LLM credentials and conflicting run modes. Each
platform holds an exclusive process lock. Order attempts are claimed in SQLite
before submission, with one attempt per asset/candle across restarts. Binance
orders use stable client IDs; ambiguous submissions are looked up instead of
blindly repeated. An unresolved attempt blocks new entries. Recovered confirmed
entries are tracked and flattened; an unknown outcome requires reconciliation.

The configured private Binance endpoint must be demo/testnet. Quotex verifies
the demo badge before clicking, distinguishes OTC from ordinary pairs, and
requires the open-deal counter to confirm an entry. Missing or mismatched UI
information blocks the order. Closed-history changes alone do not prove entry.

Non-finite model confidence/fill values, malformed JSON decisions, stale or
invalid candles and expired target candles are rejected. Daily trade/loss state
is restored from the ledger on restart. Partial sells retain the remaining
quantity and confirmed partial P/L. Unknown fills remain pending. Quotex
settlements need a broker receipt or matching asset, direction, stake and open
time; a receipt cannot settle two trades. An unmatched outcome is recorded as
invalid and blocks new entries rather than creating a guessed P/L value.

Ctrl+C or SIGTERM stops new entries and keeps the watcher running until open
positions settle. Keep the terminal and network available while draining.
The dashboard heartbeat preserves the last signal and writes status atomically.
These safeguards and automated tests do not establish profitable performance;
the 20-trade forward-demo validation is still required before a real-money review.

## Diagnosing a demo run

Daily per-platform logs are written to `logs/bot_quotex_YYYYMMDD.log` and
`logs/bot_binance_YYYYMMDD.log` with UTC timestamps, process IDs and exception
tracebacks. Known credential values are redacted from formatted log output.
`logs/runtime/events.jsonl` links decisions, order attempts/results, broker
order IDs, exit attempts/receipts/errors and settlements by decision ID and
idempotency key. An exit error leaves the position pending; it is not a win.
The SQLite ledger (`logs/ledger.db`) remains the source of trade/risk state.
LLM calls and token usage remain in `logs/llm_shadow.jsonl` and
`logs/llm_usage.jsonl`. Validation summaries are in `reports/demo_validation/`.
Tests write audit events to temporary directories, not the live event stream.

Quotex candle alignment: the live analysis view includes the current forming
candle after closed history. The council excludes that tail exactly once, so
it uses the newest completed minute. The archive remains closed-candle data.
This avoids false `stale_candles` / expired-signal blocks without relaxing the
freshness guard; a real feed outage still prevents entries.

## Small-stake execution test settings

At the owner's request, the active demo profile uses a 0.45 entry threshold,
$1 Quotex stakes and fixed $12 Binance notional. Binance retains its 1% stop
and 1.5% take-profit, with a 10-minute maximum hold during this test. One
position can be open per platform, with a $5 daily realized-loss limit and a
three-consecutive-loss stop. The previous profile is saved in
`reports/config_backups/small_demo_20261127T074752Z/`.

The advisory predictor and mandatory LLM veto review remain enabled. A `NONE`
answer stays an abstention even when its reported confidence is high. To avoid
paying for idle scans, the predictor is called only when a rule trigger exists;
a confirmation-only trend vote is insufficient. These settings persist until
restored; they are for demo execution testing, not a claim of profitability.
For the first check, use `--demo-target 3 --entry-minutes 60 --max-llm-calls 20`.
A lower threshold does not guarantee entry, a completed sample, or profit.

## Direct demo execution

`--execute-demo` on the orchestrator is an explicit operator-controlled demo
execution option. It bypasses strategy entry selection, confidence thresholds
and LLM calls. It does not generate a model prediction or imply profitability.
Quotex places one $1 CALL followed by one $1 PUT after confirmed settlement.
Binance places one ~$12 Spot BUY and closes it through the existing TP/SL or
a 30-second maximum hold, using the existing confirmed-fill watcher. Reports
are written to `reports/demo_execution/`; all actual outcomes remain logged.
These operator-directed orders are excluded from strategy learning.

Run in separate terminals after signing into the dedicated Quotex DEMO browser:

```bash
TELEGRAM_ENABLED=false .venv/bin/python -m agents.orchestrator --platform quotex --live-demo --execute-demo
TELEGRAM_ENABLED=false .venv/bin/python -m agents.orchestrator --platform binance --live-demo --execute-demo
```

Each command finishes after its small sequence or reports a blocking error.
Demo account verification, process locks, daily risk limits, durable order
attempts, protective exits and uncertainty handling remain enforced. No order
is treated as successful until its execution is confirmed. An uncertain result
blocks further orders. Profit is never guaranteed; P/L reports are gross of fees.

## Continuous demo trading

The default start and `--continuous-demo` observe each asset for five minutes,
then look for moves over a rolling one-minute price window. Each platform reports
progress toward seven entries per UTC day. Entry frequency depends on usable
quotes, qualifying setups, available positions, and risk checks.

Entries that pass the rule and risk checks are eligible for one LLM review per
asset, direction, and price excursion, up to 14 reviews per UTC day per platform.
The review uses the measured move, reversal evidence when available, payout or
estimated costs, and recent entries in that direction. A strong veto blocks the
setup. If the provider abstains or the budget runs out, qualifying entries use the
rule and risk checks. The dashboard labels each new trade by review status.
The bot stops opening positions at a daily settled P/L of −$5 on either desk.
For Binance, the loss check uses actual commissions when available and estimated
round-trip costs for fills with incomplete fee records.

The ledger supplies up to 30 confirmed results for each asset and direction.
Losses increase that setup's move threshold within a fixed range. The agent
uses a neutral prior to limit the influence of a small sample and leaves order
sizes fixed.

Binance and Quotex continuous demo entries and the Exness EA require 20–30 eligible settled outcomes from the last 30 days for the same symbol and direction. The sample must have positive net P/L and its one-sided 95% Wilson lower bound for the historical profitable-trade rate must reach 75%. Binance uses only outcomes with complete fee receipts. Desks can keep scanning without opening new trades when the evidence falls short.

- **Binance Spot** buys about 12 USDT on a qualifying drop and holds at most one
  position at a time. A rise can trigger a market sell after the estimated
  round-trip cost is covered. TP/SL and the ten-minute timeout also manage exits.
- **Quotex** opens a $1 one-minute CALL on a drop and a $1 one-minute PUT on
  a rise on the verified active chart with a payout of at least 65%.

```bash
TELEGRAM_ENABLED=false .venv/bin/python -m agents.orchestrator --platform quotex --continuous-demo
TELEGRAM_ENABLED=false .venv/bin/python -m agents.orchestrator --platform binance --continuous-demo
```

Keep the dedicated Quotex demo browser open for fills and settlement. Use
`--demo-target` for strategy validation or `--execute-demo` for a short
operator-directed order check. The Binance dashboard displays gross P/L, net
P/L for trades with complete commission receipts, and how many settled trades
are missing fees.

The continuous desks also record paper trades for the fixed, adaptive, and
reversal entry rules, plus outcomes before and after LLM review. The reversal
rule waits for a completed one-minute close to confirm the setup and requires a
return to the neutral range before another entry in the same direction. The
paper report shows daily results, mean P/L, drawdown, and quote gaps.

```bash
.venv/bin/python -m scripts.demo_comparison_report
.venv/bin/python -m scripts.demo_comparison_report --validation
```

The validation report uses completed UTC sessions from the new paper experiment.
The Binance variants compare the baseline with a cost filter and with a cost
filter plus a confirmed rebound. Quotex compares the baseline with an 80%
payout floor. Paired LLM outcomes compare the same opportunities and count a
model skip as zero simulated P/L.

Keep these variants on paper through the first 30 settled trades per rule.
The validation gate requires at least 100 settled paper trades per rule across
at least 10 sessions, positive net P/L, a positive lower 95% confidence bound
for paired improvement, and drawdown no worse than the baseline.

Quotex logs the visibility of its page when a Buy or Sell button is blocked.
Leave its chart selected in the dedicated browser window while viewing the
dashboard in another window. A dispatched click with an uncertain result
blocks new entries until a matching demo receipt proves the outcome.

Check the configured provider with one synthetic review, then run the offline
harness for budgeting, learning, and both broker paths.

```bash
.venv/bin/python -m agents.orchestrator --platform binance --check-agent
.venv/bin/python -m pytest -q tests/test_demo_trade_agent.py tests/test_price_move_demo.py
```

## Meta-labeling workflow

The meta features are opt-in. Keep `allow_live_trading: false` and leave `meta_gate.enabled: false` during collection. The existing continuous demo strategy supplies the primary entry signal.

1. **Collect candidates.** Set `meta_labeling.enabled: true` in `config/agents.yaml` and restart the continuous demo desks. Optionally enable `binance_depth` for separate read-only depth and aggregate-trade inputs. The ledger stores candidate features and hypothetical outcomes alongside the existing execution records. The desk heartbeat exposes `candidate_dropped` and `candidate_labels`. A valid record can still have a missing label if the entry quote, payout, expiry quote, or price path is unavailable. Capture starts at the configured move floor and records the observed adaptive threshold. For early skips, this threshold is the last one calculated for that asset and direction.
2. **Study OTC ticks.** Start the dedicated Quotex demo Chrome window and open an OTC chart. Keep the desired chart subscribed while recording. The recorder attaches to the running browser and writes normalized prices and timestamps.

   ```bash
   .venv/bin/python -m scripts.record_otc_ticks --seconds 3600
   .venv/bin/python -m scripts.otc_edge_study
   ```

   [Binance Spot demo market data endpoints](https://github.com/binance/binance-spot-api-docs/blob/master/demo-mode/general-info.md) describe the separate demo REST and stream endpoints.
3. **Train offline.** Install the requirements, then run the purged walk-forward evaluation. The report goes to `reports/meta_model_<date>.md`. It includes fold metrics, threshold comparisons, and a deployment verdict. Calibration PNGs and a JSON model per platform are written when there is enough data. A run with insufficient data writes an unapproved placeholder at that platform's artifact path. Use `--output` to keep experimental runs separate.

   ```bash
   .venv/bin/python -m scripts.train_meta_model
   ```

4. **Score in shadow.** Point `meta_gate.model_path` at the platform artifacts, set `meta_gate.shadow: true` and restart the desks. The RAFLAY dashboard shows hypothetical gated and ungated outcomes alongside a separate broker-settled demo row. The runtime score uses pre-review information. After an approved forward evaluation and a full window of matching broker-settled shadow trades, `meta_gate.enabled: true` can block entries. Calibration drift disables blocking for the running process. Set `meta_gate.kill_switch: true` to bypass blocking while retaining scores.
5. **Measure Binance costs and maker fills.** Enable `meta_labeling.maker_paper.enabled` to collect a maker simulation. It posts at the next fresh bid after the eligible decision and requires the ask to trade through the limit. The default timeout cancels the simulated order. The optional `market` fallback also runs on paper. To enable the separate demo cost filter, set `meta_labeling.binance_cost.enabled` and use the actual market-entry fee schedule, including any configured BNB discount.

   ```bash
   .venv/bin/python -m scripts.maker_paper_report
   ```

6. **Audit the LLM.** The audit compares recorded fresh review outcomes. For a separate test of the regime tag, enable `meta_labeling.llm_regime_tag` during collection. That test uses a new entry quote after review and a separate price-path label.

   ```bash
   .venv/bin/python -m scripts.llm_veto_audit
   ```

7. **Test the voter stack offline.** Enable `stacking_capture.enabled` when collecting forward demo trades on the existing `--demo-target` council route. The stacker requires recorded votes, broker-confirmed outcomes, and the timestamp when settlement became available. The script writes coefficients, out-of-sample contributions, and any recommended weights to `reports/recommended_voter_weights.yaml` for review. Online weight updates remain disabled.

   ```bash
   .venv/bin/python -m scripts.train_voter_stack
   ```

Reports use `logs/ledger.db` by default and accept `--db` for an alternate ledger. The [Phase 0 recon](docs/META_LABELING_RECON.md) describes the original ledger and data gaps.
