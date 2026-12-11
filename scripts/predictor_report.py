#!/usr/bin/env python3
"""Audit the live Trend Predictor: join each shadow prediction (bar t) with the NEXT bar's close, report accuracy
by confidence band with Wilson 95% CI. Break-even at an 80% payout is ~55.6%."""
import json, math, sys
from pathlib import Path
import pandas as pd
P = Path(__file__).resolve().parents[1] / "logs" / "predictor_shadow.jsonl"
def wilson(w, n, z=1.96):
    p = w/n; d = 1+z*z/n; c = p+z*z/(2*n); m = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)); return 100*(c-m)/d, 100*(c+m)/d
if not P.exists(): sys.exit("no shadow log yet")
df = pd.DataFrame([json.loads(l) for l in P.read_text().splitlines() if l.strip()])
df["bar"] = pd.to_datetime(df["bar"], utc=True); rows = []
med = df.groupby("asset")["close"].transform("median"); df = df[((df["close"] / med) - 1).abs() <= 0.01]   # drop corrupted-price rows
for a, g in df.sort_values("bar").groupby("asset"):
    g = g.drop_duplicates("bar").reset_index(drop=True)
    nxt = g["close"].shift(-1); gap = (g["bar"].shift(-1) - g["bar"]).dt.total_seconds()
    ok = (gap == 60) & (nxt != g["close"]) & nxt.notna()
    h = g[ok].copy(); h["up"] = nxt[ok] > h["close"]; rows.append(h)
if not rows: sys.exit("not enough consecutive bars yet")
d = pd.concat(rows); d["edge"] = (d.p_up - 0.5).abs(); d["hit"] = (d.p_up > 0.5) == d.up
print(f"predictions scored: {len(d)} over {d.bar.min()} .. {d.bar.max()}")
for lo, hi in ((0, 0.02), (0.02, 0.05), (0.05, 0.08), (0.08, 1)):
    s = d[(d.edge >= lo) & (d.edge < hi)]
    if len(s): w = int(s.hit.sum()); a, b = wilson(w, len(s)); print(f"  edge {lo:.2f}-{hi:.2f}: n={len(s):5d} acc={100*w/len(s):.1f}% CI[{a:.1f},{b:.1f}]")
s = d[d.edge >= 0.05]
if len(s): w = int(s.hit.sum()); a, b = wilson(w, len(s)); print(f"TRADED band (edge>=0.05): n={len(s)} acc={100*w/len(s):.1f}% CI[{a:.1f},{b:.1f}]")
