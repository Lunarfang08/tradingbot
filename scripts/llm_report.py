#!/usr/bin/env python3
"""Audit the LLM predictor: join each call (bar t) with the NEXT bar's close; accuracy of CALL/PUT calls with Wilson CI.
Break-even at an 80% payout is ~55.6%. NONE calls are counted separately (stand-asides)."""
import json, math, sys
from pathlib import Path
import pandas as pd
P = Path(__file__).resolve().parents[1] / "logs" / "llm_shadow.jsonl"
def wilson(w, n, z=1.96):
    p = w/n; d = 1+z*z/n; c = p+z*z/(2*n); m = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)); return 100*(c-m)/d, 100*(c+m)/d
if not P.exists(): sys.exit("no LLM log yet")
df = pd.DataFrame([json.loads(l) for l in P.read_text().splitlines() if l.strip()])
df["bar"] = pd.to_datetime(df["bar"], utc=True); rows = []
# Drop bars with corrupted closes (a DOM-scrape bug once wrote 5.0 into live bars) so outcomes are not mis-scored
med = df.groupby("asset")["close"].transform("median")
bad = ((df["close"] / med) - 1).abs() > 0.01
print(f"excluded {int(bad.sum())} corrupted-price rows")
df = df[~bad]
for a, g in df.sort_values("bar").groupby("asset"):
    g = g.drop_duplicates("bar").reset_index(drop=True)
    nxt = g["close"].shift(-1); gap = (g["bar"].shift(-1) - g["bar"]).dt.total_seconds()
    ok = (gap == 60) & (nxt != g["close"]) & nxt.notna()
    h = g[ok].copy(); h["up"] = nxt[ok] > h["close"]; rows.append(h)
if not rows: sys.exit("not enough consecutive bars yet")
d = pd.concat(rows); errs = int((d.error.fillna("") != "").sum())
print(f"LLM calls scored: {len(d)}  (errors/timeouts: {errs})  NONE: {(d.direction=='NONE').sum()}  CALL: {(d.direction=='CALL').sum()}  PUT: {(d.direction=='PUT').sum()}")
t = d[d.direction.isin(["CALL", "PUT"])].copy(); t["hit"] = (t.direction == "CALL") == t.up
if len(t):
    w = int(t.hit.sum()); a, b = wilson(w, len(t)); print(f"CALL/PUT calls: n={len(t)} acc={100*w/len(t):.1f}% CI[{a:.1f},{b:.1f}]")
    for hi_c in (0.55, 0.65, 0.75):
        s = t[t.confidence >= hi_c]
        if len(s): w = int(s.hit.sum()); a, b = wilson(w, len(s)); print(f"  conf>={hi_c:.2f}: n={len(s)} acc={100*w/len(s):.1f}% CI[{a:.1f},{b:.1f}]")
