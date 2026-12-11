#!/usr/bin/env python3
"""Fast scan of long-only rule families on real Binance data (train=1st half, test=2nd half).
Costs: 0.1% fee/side + 5 bps slippage/side. SL assumed first when both hit. Timeouts included."""
import sys, itertools
import numpy as np, pandas as pd
FEE, SLIP = 0.001, 0.0005

def load(sym, tf):
    df = pd.read_csv(f"data/binance_1m/{sym}_15m.csv", parse_dates=["timestamp"]).set_index("timestamp")
    if tf != "15min":
        df = df.resample(tf).agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"}).dropna()
    return df

def ind(df):
    c = df.close
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1/14, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    df["rsi"] = 100 - 100/(1 + up/dn.replace(0, np.nan))
    df["ema50"] = c.ewm(span=50, adjust=False).mean(); df["ema200"] = c.ewm(span=200, adjust=False).mean()
    tr = pd.concat([df.high-df.low, (df.high-c.shift()).abs(), (df.low-c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    df["hh"] = df.high.rolling(20).max().shift(1); df["ll"] = df.low.rolling(20).min().shift(1)
    return df

def signals(df, fam):
    c = df.close
    if fam == "pullback_uptrend": return (c > df.ema200) & (df.rsi < 35)
    if fam == "pullback_uptrend2": return (c > df.ema200) & (df.rsi < 30)
    if fam == "breakout20": return (c > df.hh) & (c > df.ema200)
    if fam == "oversold": return df.rsi < 25
    if fam == "ema_cross": return (df.ema50 > df.ema200) & (df.ema50.shift() <= df.ema200.shift())
    raise ValueError

def sim(df, sig, slx, tpx, hold):
    o, h, l, c, a = (df[k].to_numpy() for k in ("open","high","low","close","atr"))
    idx = np.flatnonzero(sig.to_numpy()); out = []; nxt = 0
    for i in idx:
        if i < nxt or i+2 >= len(df) or np.isnan(a[i]): continue
        e = o[i+1]*(1+SLIP); s = e - slx*a[i]; t = e + tpx*a[i]; res = None
        for j in range(i+1, min(i+1+hold, len(df))):
            if l[j] <= s: res = s*(1-SLIP); break
            if h[j] >= t: res = t*(1-SLIP); break
        if res is None: j = min(i+hold, len(df)-1); res = c[j]*(1-SLIP)
        out.append((df.index[i], (res-e)/e - 2*FEE)); nxt = j+1
    return pd.DataFrame(out, columns=["t","ret"])

rows = []
for sym in ("btcusdt","ethusdt"):
    for tf in ("15min","1h","4h"):
        df = ind(load(sym, tf)); mid = df.index[len(df)//2]
        for fam in ("pullback_uptrend","pullback_uptrend2","breakout20","oversold","ema_cross"):
            sg = signals(df, fam)
            for slx, tpx, hold in itertools.product((1.5,2.5),(2,4),(24,96)):
                t = sim(df, sg, slx, tpx, hold)
                tr, te = t[t.t < mid], t[t.t >= mid]
                if len(tr) < 15 or len(te) < 15: continue
                rows.append((sym, tf, fam, slx, tpx, hold, len(tr), 100*tr.ret.mean(), len(te), 100*te.ret.mean(), 100*(te.ret>0).mean()))
r = pd.DataFrame(rows, columns=["sym","tf","fam","slx","tpx","hold","n_tr","tr_avg%","n_te","te_avg%","te_win%"])
r.to_csv("reports/binance_scan.csv", index=False)
ok = r[(r["tr_avg%"] > 0) & (r["te_avg%"] > 0)].sort_values("te_avg%", ascending=False)
print("configs tested:", len(r), "| positive on BOTH halves:", len(ok))
print(ok.head(15).to_string(index=False))
print("\nmedian test avg% over all configs:", round(r["te_avg%"].median(), 3), "| share positive in test:", round(100*(r["te_avg%"]>0).mean(), 1), "%")
