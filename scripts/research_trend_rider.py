#!/usr/bin/env python3
"""Backtest the combined daily trend-regime rule (shared/regime.py) as a hold strategy. Costs 0.15%/side."""
import sys, numpy as np, pandas as pd
sys.path.insert(0, ".")
from shared.regime import regime_score
SYMS = ["btcusdt","ethusdt","bnbusdt","solusdt","xrpusdt","adausdt","dogeusdt"]; COST = 0.0015
def ride(df, enter, exit_):
    sc = regime_score(df).shift(1)                       # decision uses previous completed day
    pos, p = np.zeros(len(df)), 0
    for i, s in enumerate(sc.to_numpy()):
        if s == s:
            if p == 0 and s >= enter: p = 1
            elif p == 1 and s <= exit_: p = 0
        pos[i] = p
    pos = pd.Series(pos, index=df.index)
    r = df.close.pct_change().fillna(0) * pos - pos.diff().abs().fillna(pos.abs()) * COST
    return r, pos
def st(r, pos):
    eq = (1+r).cumprod(); yrs = len(r)/365
    return dict(cagr=100*(eq.iloc[-1]**(1/yrs)-1), sharpe=r.mean()/r.std()*np.sqrt(365) if r.std() else 0, dd=100*(eq/eq.cummax()-1).min(), expo=100*pos.mean(), trades=int((pos.diff().abs()>0).sum()//2))
data = {s: pd.read_csv(f"data/binance_long/{s}_1d.csv", parse_dates=["timestamp"]).set_index("timestamp") for s in SYMS}
print(f"{'rule':<22}{'period':<11}{'CAGR%':>8}{'Sharpe':>8}{'MaxDD%':>8}{'expo%':>7}{'trades':>8}")
bh = pd.concat([d.close.pct_change().fillna(0) for d in data.values()], axis=1).mean(axis=1)
for lab, sl in (("FULL", slice(None)), ("TRAIN20-23", slice("2020","2023")), ("TEST24-26", slice("2024","2026"))):
    x = st(bh.loc[sl], pd.Series(1.0, index=bh.loc[sl].index)); print(f"{'buy&hold EW':<22}{lab:<11}{x['cagr']:8.1f}{x['sharpe']:8.2f}{x['dd']:8.1f}{100:7.0f}{0:8d}")
for enter, exit_ in ((4/7, 2/7), (4/7, 3/7), (5/7, 2/7), (3/7, 1/7)):
    rs, ps = [], []
    for d in data.values(): r, p = ride(d, enter, exit_); rs.append(r); ps.append(p)
    R = pd.concat(rs, axis=1).fillna(0).mean(axis=1); P = pd.concat(ps, axis=1).mean(axis=1)
    for lab, sl in (("FULL", slice(None)), ("TRAIN20-23", slice("2020","2023")), ("TEST24-26", slice("2024","2026"))):
        x = st(R.loc[sl], P.loc[sl]); print(f"{f'enter>={enter:.2f} exit<={exit_:.2f}':<22}{lab:<11}{x['cagr']:8.1f}{x['sharpe']:8.2f}{x['dd']:8.1f}{x['expo']:7.0f}{x['trades']:8d}")
# single-coin views for the two coins the bot trades
for s in ("btcusdt","ethusdt"):
    r, p = ride(data[s], 4/7, 2/7); b = data[s].close.pct_change().fillna(0)
    for lab, sl in (("FULL", slice(None)), ("TEST24-26", slice("2024","2026"))):
        a, h = st(r.loc[sl], p.loc[sl]), st(b.loc[sl], pd.Series(1.0, index=b.loc[sl].index))
        print(f"{s.upper()} {lab}: rider CAGR {a['cagr']:.0f}% DD {a['dd']:.0f}% Sharpe {a['sharpe']:.2f} | hold CAGR {h['cagr']:.0f}% DD {h['dd']:.0f}% Sharpe {h['sharpe']:.2f}")
sc = {s: regime_score(d).iloc[-1] for s, d in data.items()}; print("latest score by coin (as of", list(data.values())[0].index[-1].date(), "):", {k: round(v, 2) for k, v in sc.items()})
