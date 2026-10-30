# Sentinel Desk

Hybrid multi-agent trading desk for **Quotex demo** and **Binance testnet**.

## Rules

- Math agents vote; LLM (Groq/OpenRouter) may **only veto** — never force a trade.
- Live trading stays locked (`allow_live_trading: false`).
- Accuracy target is selectivity (high confidence only), not a profit guarantee.

## Agents

1. MarketSentinel — regime / session / chaos block  
2. SignalCouncil — RSI+EMA+BB, candle, MTF, mean-reversion voters  
3. RiskWarden — payout, cooldowns, daily limits, emergency stop, **careful mode after losses**  
4. LLM Oracle — optional veto  
5. ConfidenceGate — `min_confidence` threshold (raised after mistakes)  
6. Executor — demo/testnet or dry-run (stake cut when careful)  
7. TradeWatcher — settlement → ledger  
8. Learner — **online after each settled trade** + offline `--learn`  

### Learning + careful trading

- Every settled win/loss updates RiskWarden careful state and the online Learner.
- After a **loss**: raise `min_confidence`, cut stake, extend cooldown, brief pause; hard stop after `consecutive_loss_stop`.
- After **wins**: ease stake/confidence back gradually (`wins_to_ease`).
- Online Learner nudges `config/weights.yaml` (voter weights when enough samples) so agents that were right get more weight.
- Nightly/full recompute: `python -m agents.orchestrator --platform quotex --learn`  


## Reliability notes

- Quotex `--live-demo`: start Chrome with `bash scripts/start_quotex_chrome.sh`, then attach via CDP.
- Quotex place aborts if stake unverified, entry missing, or chart asset mismatch.
- Binance dry-run does not ghost `open_trades`; `--live-demo` purges dry ghosts and reconciles balances.
- Learner runs only on settled win/loss.

## Commands

```bash
source .venv/bin/activate
python -m dashboard.app
python scripts/desk_status.py
python -m agents.orchestrator --platform quotex --replay data/sample_eurusd_1m.csv --once
python -m agents.orchestrator --platform binance --once
python -m agents.orchestrator --platform binance --live-demo
# Quotex demo (after start_quotex_chrome.sh + DEMO login):
python -m agents.orchestrator --platform quotex --live-demo
python scripts/calibrate_sentinel.py --csv data/sample_eurusd_1m.csv --write-weights
python -m agents.orchestrator --platform quotex --learn
```

Config: `config/agents.yaml`, `config/weights.yaml`, `config/quotex.yaml`, `config/binance.yaml`. Ledger: `logs/ledger.db`.
