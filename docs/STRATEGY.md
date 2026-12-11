# Trading Strategy Specification (Locked Defaults)

**Status:** Locked for v1 implementation  
**Date locked:** 2026-10-22  

These rules come from the requirements PDF examples and mandatory risk controls. They are the **default strategy** until the Project Owner issues a written change. All numeric parameters are editable via config files without code changes.

Shared signal family (all platforms): **RSI + EMA crossover confirmation**.

---

## Shared indicator definitions

| Indicator | Default settings | Notes |
|-----------|------------------|-------|
| RSI | Period 14 | Overbought ≥ 70, oversold ≤ 30 |
| EMA Fast | Period 9 | Close price |
| EMA Slow | Period 21 | Close price |
| Bollinger Bands | Period 20, std 2 | Optional confirmation filter (ON by default for Quotex) |
| Candlestick patterns | Engulfing, pin bar (hammer/shooting star) | Optional confirmation (OFF by default) |

**Bullish confirmation (BUY / CALL):**

1. RSI crosses up from ≤ 30 (or RSI < 35 and rising) on the signal bar **or within the last `rsi_lookback_bars` (default 12)**, **and**
2. EMA Fast crosses above EMA Slow (or EMA Fast > EMA Slow and cross occurred within last 2 closed candles), **and**
3. If Bollinger filter ON: price touches or closes below lower band within last `bollinger_lookback_bars` (default 12), **and**
4. If candle-pattern filter ON: bullish engulfing or hammer on signal candle.

**Bearish confirmation (SELL / PUT):** mirror of the above (RSI ≥ 70 / falling; EMA Fast cross below Slow; upper band; bearish engulfing / shooting star).

**Skip trade when:** conflicting signals, missing candles, indicator warmup incomplete, or any risk filter fails.

---

## 1. Quotex (Binary options)

| Parameter | Default |
|-----------|---------|
| Mode | Demo first (`account_mode: demo`) |
| Assets | EUR/USD, GBP/USD, OTC equivalents when listed |
| Chart timeframe | 1-minute |
| Expiry | 1 minute (configurable: 1m / 2m / 5m) |
| Direction | CALL or PUT from signal |
| Stake | Fixed `$2` (config); optional `%` of balance |
| Payout filter | Trade only if payout ≥ **80%** |
| Martingale | **OFF**; if ON → max **3** steps, multiplier 2.0 |
| Daily loss limit | `$20` or 10% of starting daily balance (whichever config chooses; default fixed `$20`) |
| Daily trade limit | **30** |
| Consecutive loss stop | **3** |
| Session | Auto-reconnect on expired session; never bypass security |

**Entry:** On closed candle, if bullish rules → CALL; bearish → PUT; else skip.  
**Exit:** Binary settlement at expiry (no classic SL/TP).  
**Logging:** timestamp, asset, direction, expiry, stake, payout, result, P/L.

---

## 2. Exness (Forex — MT5 EA)

| Parameter | Default |
|-----------|---------|
| Platform | MetaTrader 5 / MQL5 |
| Pairs | EURUSD, GBPUSD, USDJPY |
| Timeframe | M15 |
| Risk per trade | **1%** of equity |
| Stop Loss | 1.5 × ATR(14) from entry (fallback: 30 points instrument-dependent via config) |
| Take Profit | Risk:Reward **1:2** from SL distance |
| Trailing stop | OFF by default; distance = 1.0 × ATR when ON |
| Spread filter | Skip if spread > config max (default 25 points for majors) |
| News filter | ON — pause ±30 minutes around high-impact USD/EUR/GBP news |
| Session filter | London + New York only (07:00–21:00 server/config timezone) |
| Max open trades | **3** |
| Daily loss limit | **5%** of day-start equity |
| Max drawdown | **15%** from peak equity (halt new trades) |
| Magic number | `26042201` |
| Hedging / grid / martingale | All **OFF** |

**Entry:** Signal on closed M15 bar → market BUY/SELL with SL+TP attached immediately.  
**Exit:** TP, SL, trailing (if ON), or opposite signal close (config: `close_on_opposite: true`).

---

## 3. Binance (Crypto — Spot v1)

| Parameter | Default |
|-----------|---------|
| Market | **Spot** (Futures out of scope for v1) |
| Pairs | BTC/USDT, ETH/USDT |
| Timeframe | 15m |
| Position size | **2%** of free USDT balance per trade |
| Stop Loss | 2% below entry (long) / above entry (short not used on spot-long-only) |
| Take Profit | 4% (1:2 R:R) |
| Trailing stop | OFF by default |
| Order types | Market entry; stop-limit / OCO for exits where supported |
| Daily loss limit | **5%** of day-start equity |
| Daily trade limit | **20** |
| Max open positions | **2** |
| Consecutive loss stop | **4** |
| Fees / slippage in backtest | Taker 0.1% + 5 bps slippage assumption |

**Entry:** Long-only on Spot when bullish rules fire.  
**Exit:** TP / SL / trailing; sell to USDT. No shorting in v1 Spot.

---

## Config ownership

Every parameter above must live in platform config files (`config/quotex.yaml`, `config/exness.ini` / EA inputs, `config/binance.yaml`). Changing strategy thresholds does not require editing strategy source, only config (and EA inputs for Exness).
