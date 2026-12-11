# Risk single source of truth

**Desk authority:** [`config/agents.yaml`](../config/agents.yaml) `risk:` and `platforms.*.stake|notional`.

Platform YAML must match these knobs or desk startup raises `RiskConfigMismatch`.

| Knob | agents.yaml | quotex.yaml | binance.yaml | exness.ini / EA |
|------|-------------|-------------|--------------|-----------------|
| Daily loss | `risk.daily_loss_limit_usd: 5` | `risk.daily_loss_limit_usd: 5` | `risk.daily_loss_limit_usd: 5` | `DailyLossPercent` (equity %) — keep conservative; EA has no USD ledger |
| Daily trade limit | `30` | `30` | `30` | `MaxOpenTrades` (open concurrent, not daily count) |
| Consecutive loss stop | `3` | `3` | `3` | `MaxConsecutiveLosses: 3` |
| Min payout / edge | `min_payout_percent: 80` (price_move demo may use 65) | `payout_filter.min_payout_percent: 80` | n/a | `MinProfitProbabilityPercent: 75` (= 0.75) |
| Stake / notional | Quotex `stake: 1.0`; Binance `min/max_notional_usdt: 12` | `stake.fixed_amount: 1.0` | `position.min/max_notional_usdt: 12` | `RiskPercentX100: 100` (1% equity) |
| Live lock | `shared.allow_live_trading: false` | `account_mode: demo` | `use_demo: true` | `ACCOUNT_TRADE_MODE_DEMO` in `OnInit` |
| Emergency | `shared.emergency_stop` + `logs/runtime/emergency.flag` | desk blocks entries | flatten via `binance.flatten` | `raflay_emergency.stop` in MQL5/Files |

Assert helper: [`shared/risk_ssot.py`](../shared/risk_ssot.py).
