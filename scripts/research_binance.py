#!/usr/bin/env python3
"""Honest Binance Spot backtest: current strategy, SL/TP with timeouts INCLUDED, fees both sides,
SL assumed first when both hit in one bar, entry at NEXT bar open. Reports expectancy + Wilson CI."""
import argparse, math, sys
from pathlib import Path
import numpy as np, pandas as pd
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from shared.config_loader import load_binance, load_env
from shared.signals import Side, evaluate

def wilson(w, n, z=1.96):
    if n == 0: return 0, 0
    p = w / n; d = 1 + z*z/n; c = p + z*z/(2*n); m = z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))
    return 100*(c-m)/d, 100*(c+m)/d

def run(df, scfg, sl, tp, hold, fee, slip, stride=1, window=150, regime=None, thr=0.5):
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    rows, i, n = [], window, len(df)
    while i < n - 2:
        if regime is not None:
            r = regime.get(df.index[i].normalize())
            if r is None or r < thr:
                i += stride; continue
        sig = evaluate(df.iloc[i-window:i+1], scfg, binary=False)
        if sig.side != Side.BUY:
            i += stride; continue
        e = o[i+1] * (1 + slip); stop, take = e*(1-sl), e*(1+tp); out = None
        for j in range(i+1, min(i+1+hold, n)):
            if l[j] <= stop: out = ("loss", stop*(1-slip)); break
            if h[j] >= take: out = ("win", take*(1-slip)); break
        if out is None:
            j = min(i+hold, n-1); out = ("timeout", c[j]*(1-slip))
        ret = (out[1]-e)/e - 2*fee
        rows.append((df.index[i], out[0], ret)); i = j + 1
    return pd.DataFrame(rows, columns=["t", "res", "ret"])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True); ap.add_argument("--sl", type=float); ap.add_argument("--tp", type=float)
    ap.add_argument("--hold", type=int, default=50); ap.add_argument("--regime", default=""); ap.add_argument("--thr", type=float, default=0.5); ap.add_argument("--stride", type=int, default=1)
    a = ap.parse_args(); load_env(); cfg = load_binance()
    df = pd.read_csv(a.csv); df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True); df = df.set_index("timestamp")
    ex = cfg["exits"]; sl = (a.sl or ex["stop_loss_percent"])/100; tp = (a.tp or ex["take_profit_percent"])/100
    fee = cfg["backtest"]["fee_rate"]; slip = cfg["backtest"]["slippage_bps"]/1e4
    reg = None
    if a.regime:
        from shared.regime import regime_score
        d = pd.read_csv(f"data/binance_long/{a.regime}_1d.csv", parse_dates=["timestamp"]).set_index("timestamp")
        sc = regime_score(d).shift(1)           # use only the previous COMPLETED day
        reg = {k.normalize(): v for k, v in sc.items() if v == v}
    t = run(df, cfg["strategy"], sl, tp, a.hold, fee, slip, a.stride, regime=reg, thr=a.thr)
    n = len(t); w = (t.ret > 0).sum()
    lo, hi = wilson(w, n)
    be = (sl + 2*fee + slip*2) / (sl + tp)
    print(f"{Path(a.csv).name} SL={sl*100:.2f}% TP={tp*100:.2f}% hold={a.hold} trades={n} "
          f"win={w} ({100*w/max(n,1):.1f}%, CI {lo:.1f}-{hi:.1f}) approx break-even≈{100*be:.0f}% "
          f"avg_ret={100*t.ret.mean():+.3f}% total={100*t.ret.sum():+.1f}% timeouts={(t.res=='timeout').sum()}")
    if n:
        half = t.t.iloc[n//2]
        for nm, s in (("1st half", t[t.t < half]), ("2nd half", t[t.t >= half])):
            print(f"  {nm}: n={len(s)} win%={100*(s.ret>0).mean():.1f} avg={100*s.ret.mean():+.3f}%")
main()
