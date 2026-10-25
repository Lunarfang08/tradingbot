# Accuracy & Acceptance Protocol (>95%)

**Status:** Locked proposal for joint approval with Project Owner  
**Date locked:** 2026-10-22  
**Applies primarily to:** Quotex bot (contractual acceptance). Exness and Binance use the same report format for transparency, without the agreement’s >95% gate unless extended in writing.

> Per the agreement: an accuracy result of **exactly 95% does not pass**. Target is **greater than 95%**. This is **not** a guarantee of live profit.

---

## 1. Metric definition (Quotex — primary)

**Primary metric — Settled-trade directional accuracy**

\[
\text{Accuracy} = \frac{\text{Winning settled trades}}{\text{Total evaluated settled trades}} \times 100
\]

| Term | Definition |
|------|------------|
| CALL win | At expiry, asset price ≥ entry reference price used by Quotex for settlement |
| PUT win | At expiry, asset price ≤ entry reference price used by Quotex for settlement |
| Evaluated trade | A trade the bot actually placed that reached expiry with a recorded result |
| Excluded | Rejected orders, connection failures before fill, manual interventions, trades outside configured assets/expiry |

**Secondary metrics (reported, not the >95% gate):**

- Net P/L after payouts (demo)  
- Max drawdown  
- Profit factor  
- Average win / average loss  
- Total trades  
- Backtest vs forward-test comparison  

**Explicit non-interchangeability:** Signal-classification accuracy, win rate, and profitability are different. Only the primary metric above is used for the >95% acceptance threshold unless the Owner amends this document in writing.

---

## 2. Test datasets & conditions

### Stage A — Historical / simulated backtest (Quotex)

| Item | Value |
|------|-------|
| Assets | EUR/USD, GBP/USD (and OTC mirrors if used live) |
| Expiry | Same as config default (1m) |
| Candle TF | 1m |
| History window | Minimum **30 calendar days** of 1m candles (prefer 90 days if available) |
| Warmup | Discard first 50 bars for indicator warmup |
| Min evaluated trades | **≥ 200** settled signals |
| Costs | Apply configured payout only when ≥ payout filter; otherwise skip (not a loss) |

### Stage B — Demo forward test (Quotex)

| Item | Value |
|------|-------|
| Environment | Quotex **demo** only |
| Duration | **≥ 14 days** continuous (target 2–4 weeks per requirements) |
| Min evaluated trades | **≥ 100** settled demo trades |
| Same config | Identical strategy/risk config as intended handover defaults |

### Stage C — Exness / Binance (reporting only)

- Exness: MT5 Strategy Tester ≥ **1 year** on EURUSD M15 + ≥ **14 days** demo forward test  
- Binance: Historical backtest with **0.1% fees + 5 bps slippage** + ≥ **14 days** testnet/paper  
- Report same secondary metrics; no contractual >95% gate unless added later  

---

## 3. Pass / fail rules

| Gate | Pass condition |
|------|----------------|
| Quotex accuracy | Stage B (demo forward) Accuracy **> 95%** on ≥ 100 evaluated trades |
| Quotex supporting | Stage A backtest Accuracy **> 95%** on ≥ 200 trades (must be disclosed even if Stage B is the contractual gate) |
| Stability | No reproducible crash loops; risk limits halt trading correctly; no duplicate fills in test log |
| Safety | Demo-only until Owner authorizes live |

If Stage B fails: remediation period per agreement, then retest Stages A–B. Payment consequences follow the signed agreement (issues alone do not auto-forfeit pay).

---

## 4. False positives / negatives / invalids

| Case | Treatment |
|------|-----------|
| Signal generated but payout filter skips | **Not** counted in denominator |
| Signal generated but daily/risk limit blocks | **Not** counted |
| Filled trade, wrong direction vs settlement | Count as **loss** (incorrect) |
| Filled trade, correct direction | Count as **win** |
| Missing settlement price / platform outage | Mark **invalid**; exclude from denominator; log separately |
| Martingale recovery legs | Each filled leg counts separately |

---

## 5. Reporting format

Each test run produces `reports/<platform>/<run_id>/`:

```text
summary.json          # machine-readable metrics
summary.md            # human-readable report
trades.csv            # one row per evaluated trade
invalids.csv          # excluded events
config_snapshot.yaml  # exact config used
```

`summary.md` must include:

1. Accuracy formula used  
2. Dataset / date range / assets  
3. Win rate (accuracy), trade count, net P/L, max DD, profit factor, avg win, avg loss  
4. Backtest vs forward comparison table  
5. Known limitations  
6. Statement that results do not guarantee future live performance  

---

## 6. Independent evaluation

Per agreement: after internal testing, submit to up to two independent software houses when evaluators, scope, and costs are agreed. Evaluators must receive this protocol + config snapshot + reproduction steps. Rejection requires a specific failed criterion and evidence (not a vague “has errors”).

---

## 7. Owner acknowledgment

This protocol is the written accuracy definition required before development testing begins. Changing the metric, sample size, or gate requires written change control.
