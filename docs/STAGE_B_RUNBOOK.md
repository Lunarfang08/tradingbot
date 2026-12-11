# Stage B / full-stack validation runbook

Demo only. Keep `allow_live_trading: false`.

## Freeze

```bash
source .venv/bin/activate
python scripts/freeze_protocol_config.py --tag stageB_preflight
```

Do **not** loosen `min_profit_probability`, move floors, or daily loss caps after freeze.

## Start stack

See [`scripts/start_full_stack.sh`](../scripts/start_full_stack.sh). Confirm Quotex UI shows **DEMO ACCOUNT** before the Quotex desk runs.

## Meta-gate

Keep `meta_gate.enabled: false` and optionally `shadow: true` during collection. Enable only after a calibrated shadow window in `config/agents.yaml`.

## Reports

```bash
python scripts/write_demo_validation_report.py --target 100
python scripts/desk_status.py
```

Quotex pass: settled accuracy **>95%**, ≥100 evaluated trades, ≥14 days, same frozen config.  
Binance / Exness JSON files are transparency-only unless the owner extends the gate in writing ([ACCURACY_PROTOCOL.md](ACCURACY_PROTOCOL.md)).
