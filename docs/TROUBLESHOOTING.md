# Troubleshooting

## Quotex

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `waiting_candles` forever | No WS/DOM candles and no CSV | Pass `--candles-csv`, run `scripts/capture_quotex_ws.py` to calibrate, or wait for feed; check `logs/quotex_ws/` |
| Login stuck / captcha | Site security | Complete captcha manually in the opened browser; re-run. Do not bypass. |
| Settlement always `invalid` | WS settlement not matched / UI history empty | Capture frames, check `TradeWatcher` logs; ensure `--live-demo` with `trading_enabled: true` on **demo** only |
| Payout filter blocks all | Selector miss or low payout | Retune `selectors.payout_label` in `config/quotex.yaml`; confirm asset payout ≥ 85% |
| Session drops | Cookie expiry | `session.auto_reconnect: true`; raise `max_reconnect_attempts` |

## Binance

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Auth / -2015 | Wrong keys or IP | Use demo/testnet keys from `.env`; check `use_demo` / `use_testnet` in `config/binance.yaml` |
| TP only, no SL | OCO unsupported on endpoint | Code falls back to separate STOP_LOSS_LIMIT; check logs for `SL placement failed` |
| Duplicate buys | Bar key / open meta reset | Restart after crash; open positions reconciled via `fetch_open_orders` |

## Exness

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Init failed | Hedging/Grid/Martingale true | Keep all three `false` (STRATEGY) |
| Trailing never moves | Timer not running | Ensure build has `EventSetTimer` in `OnInit` (v1.10+) |
| News filter never pauses | Missing CSV | Copy `data/news_calendar.csv` → MT5 `MQL5/Files/news_calendar.csv` |
| Cannot log in | Missing server | Set `EXNESS_MT5_SERVER` in `.env` (still needed from owner) |

## Telegram

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| No alerts | Token/chat/network | `scripts/verify_telegram.py`; `TELEGRAM_ENABLED=true` |
| `/stop` ignored | Listener not running | Start `scripts/telegram_command_listener.py` or use dashboard emergency stop |

## Reports / Stage A

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `evaluated_trades < 200` | Short CSV / few signals | Generate longer history: `python scripts/generate_sample_ohlcv.py --bars 50000 --out data/eurusd_1m_stageA.csv` then `python scripts/run_stage_a_quotex.py --csv …` |
| Accuracy ≤ 95% | Strategy selectivity | Honest failure is expected until Stage B evidence; do not claim pass |

## Safety locks

- `allow_live_trading: false` — real money blocked.
- `emergency_stop: true` — all desks halt new trades after config reload.
- Clear stop: set `emergency_stop: false` and restore `trading_enabled` only when intentional.
