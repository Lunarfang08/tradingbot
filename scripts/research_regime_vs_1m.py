#!/usr/bin/env python3
"""Does a higher-timeframe 'market goes up/down' prediction help next-N-minute direction (binary option outcome)?
Tests BTC/ETH 1m (real Binance) and live Quotex EURUSD archive. Accuracy = wins/(wins+ties excluded), Wilson CI."""
import math, numpy as np, pandas as pd
def wilson(w, n, z=1.96):
    p = w/n; d = 1+z*z/n; c = p+z*z/(2*n); m = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)); return 100*(c-m)/d, 100*(c+m)/d
def test(name, df, hold=1):
    c = df.close
    feats = {"ret_1h>0": c.pct_change(60) > 0, "ret_4h>0": c.pct_change(240) > 0, "ret_24h>0": c.pct_change(1440) > 0,
             "above_ema_4h": c > c.ewm(span=240, adjust=False).mean(), "above_ema_1d": c > c.ewm(span=1440, adjust=False).mean()}
    fut = c.shift(-hold) - c; ok = fut != 0
    print(f"\n{name}: {len(df)} bars, hold={hold}m, base P(up)={100*(fut[ok]>0).mean():.2f}%")
    for k, up in feats.items():
        valid = up.notna() & ok & c.pct_change(1440).notna()
        # follow the trend: CALL when up-regime else PUT
        win = ((fut > 0) == up)[valid]; n = len(win); w = int(win.sum()); lo, hi = wilson(w, n)
        print(f"  follow {k:13s} n={n:7d} acc={100*w/n:.2f}% CI[{lo:.2f},{hi:.2f}]  (need ~55.6% at 80% payout)")
for sym in ("btcusdt", "ethusdt"):
    df = pd.read_csv(f"data/binance_1m/{sym}_1m.csv", parse_dates=[0]); df = df.set_index(df.columns[0])
    for h in (1, 5): test(sym.upper(), df, h)
q = pd.read_csv("data/quotex_live/eurusd_1m.csv", parse_dates=[0]).set_index("timestamp") if "timestamp" in pd.read_csv("data/quotex_live/eurusd_1m.csv", nrows=1).columns else None
if q is not None: test("QUOTEX EURUSD live archive", q, 1)
