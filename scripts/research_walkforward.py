#!/usr/bin/env python3
"""Walk-forward research: does ANY feature set predict next-N-minute direction better than break-even?
Train on past months only, test on the following month. Reports accuracy on high-confidence trades.
"""
import sys, math, argparse
from pathlib import Path
import numpy as np, pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
ROOT = Path(__file__).resolve().parents[1]

def rsi(c, n=14):
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100/(1+up/dn.replace(0, np.nan))

def features(df):
    c = df.close; r = np.log(c).diff()
    f = pd.DataFrame(index=df.index)
    for k in (1,2,3,5,10,15,30,60): f[f"ret{k}"] = np.log(c).diff(k)
    f["rsi14"] = rsi(c,14); f["rsi5"] = rsi(c,5)
    f["ema_gap"] = (c.ewm(span=9).mean()-c.ewm(span=21).mean())/c
    m = c.rolling(20).mean(); s = c.rolling(20).std()
    f["bbz"] = (c-m)/s
    f["vol10"] = r.rolling(10).std(); f["vol60"] = r.rolling(60).std()
    f["volu"] = np.log1p(df.volume)-np.log1p(df.volume.rolling(60).mean())
    rng = (df.high-df.low).replace(0,np.nan)
    f["body"] = (df.close-df.open)/rng; f["upw"] = (df.high-df[["open","close"]].max(axis=1))/rng
    f["loww"] = (df[["open","close"]].min(axis=1)-df.low)/rng
    f["hour"] = df.index.hour; f["min"] = df.index.minute
    return f.replace([np.inf,-np.inf], np.nan)

def wilson(w,n,z=1.96):
    if n==0: return (float('nan'),)*2
    p=w/n; d=1+z*z/n; c=p+z*z/(2*n); m=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)); return (c-m)/d,(c+m)/d

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--sym", default="btcusdt"); ap.add_argument("--horizon", type=int, default=1)
    ap.add_argument("--delay", type=int, default=0, help="bars between signal close and entry (execution latency)")
    ap.add_argument("--payout", type=float, default=0.80); ap.add_argument("--min-train-months", type=int, default=3)
    a = ap.parse_args()
    df = pd.read_csv(ROOT/f"data/binance_1m/{a.sym}_1m.csv", parse_dates=["timestamp"]).set_index("timestamp")
    X = features(df); ent = df.close.shift(-a.delay) if a.delay else df.close
    fut = df.close.shift(-(a.horizon+a.delay))
    y = (fut > ent).astype(int); valid = fut.notna() & ent.notna() & (fut != ent) & X.notna().all(axis=1)
    X, y = X[valid], y[valid]
    months = X.index.to_period("M"); uniq = sorted(months.unique())
    be = 1/(1+a.payout); print(f"{a.sym} horizon={a.horizon}m delay={a.delay}m bars={len(X)} breakeven={be*100:.1f}% base_up={y.mean()*100:.2f}%")
    res = {t: [0,0] for t in (0.0,0.52,0.55,0.58,0.60)}
    for i in range(a.min_train_months, len(uniq)):
        tr = months < uniq[i]; te = months == uniq[i]
        Xtr, ytr = X[tr], y[tr]
        if len(Xtr) > 400_000: Xtr, ytr = Xtr.iloc[-400_000:], ytr.iloc[-400_000:]
        m = HistGradientBoostingClassifier(max_iter=150, learning_rate=0.05, max_depth=4, l2_regularization=1.0).fit(Xtr, ytr)
        p = m.predict_proba(X[te])[:,1]; conf = np.maximum(p,1-p); pred = (p>0.5).astype(int); yt = y[te].values
        row=[]
        for t in res:
            sel = conf>=t if t>0 else np.ones(len(conf),bool)
            n=int(sel.sum()); w=int((pred[sel]==yt[sel]).sum()); res[t][0]+=w; res[t][1]+=n
            if t in (0.0,0.55): row.append(f"conf>={t}: n={n} acc={w/max(n,1)*100:.1f}")
        print(str(uniq[i]), " | ".join(row), flush=True)
    print("OOS TOTAL")
    for t,(w,n) in res.items():
        lo,hi = wilson(w,n); print(f"  conf>={t:.2f}: n={n} acc={w/max(n,1)*100:.2f}% 95%CI [{lo*100:.1f},{hi*100:.1f}]  edge_vs_breakeven={'YES' if lo>be else 'no'}")
main()
