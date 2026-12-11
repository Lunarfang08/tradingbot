#!/usr/bin/env python3
"""Literature-standard strategies on 7 coins, DAILY, long-only spot, costs 0.1%+5bp per side.
Parameters are the textbook ones (NOT tuned). Signal at close t -> position from t+1 (no look-ahead).
Reports full / train(2020-23) / test(2024-26) so selection can't hide behind one regime."""
import numpy as np, pandas as pd
from pathlib import Path
D = Path("data/binance_long"); SYMS = ["btcusdt","ethusdt","bnbusdt","solusdt","xrpusdt","adausdt","dogeusdt"]
COST = 0.001 + 0.0005

def load(s):
    return pd.read_csv(D/f"{s}_1d.csv", parse_dates=["timestamp"]).set_index("timestamp")

def rsi(c, n):
    d = c.diff(); u = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean(); v = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100/(1+u/v.replace(0, np.nan))

def atr(df, n):
    tr = pd.concat([df.high-df.low, (df.high-df.close.shift()).abs(), (df.low-df.close.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False).mean()

def state_machine(entry, exit_):
    e = entry.fillna(False).to_numpy(); x = exit_.fillna(False).to_numpy()
    pos = np.zeros(len(e)); p = 0
    for i in range(len(e)):
        if p == 0 and e[i]: p = 1
        elif p == 1 and x[i]: p = 0
        pos[i] = p
    return pd.Series(pos, index=entry.index)

def strat(df, name):
    c = df.close
    if name == "buy_hold": return pd.Series(1.0, index=df.index)
    if name == "tsmom_30": return (c.pct_change(30) > 0).astype(float)
    if name == "tsmom_90": return (c.pct_change(90) > 0).astype(float)
    if name == "tsmom_180": return (c.pct_change(180) > 0).astype(float)
    if name == "above_sma200": return (c > c.rolling(200).mean()).astype(float)
    if name == "ema50_200": return (c.ewm(span=50, adjust=False).mean() > c.ewm(span=200, adjust=False).mean()).astype(float)
    if name == "donchian_20_10": return state_machine(c > df.high.rolling(20).max().shift(1), c < df.low.rolling(10).min().shift(1))
    if name == "turtle_55_20": return state_machine(c > df.high.rolling(55).max().shift(1), c < df.low.rolling(20).min().shift(1))
    if name == "supertrend_10_3":
        a = atr(df, 10); hl = (df.high+df.low)/2; ub = (hl+3*a).copy(); lb = (hl-3*a).copy(); trend = np.ones(len(df)); fu, fl = ub.copy(), lb.copy()
        for i in range(1, len(df)):
            fu.iloc[i] = ub.iloc[i] if (ub.iloc[i] < fu.iloc[i-1] or c.iloc[i-1] > fu.iloc[i-1]) else fu.iloc[i-1]
            fl.iloc[i] = lb.iloc[i] if (lb.iloc[i] > fl.iloc[i-1] or c.iloc[i-1] < fl.iloc[i-1]) else fl.iloc[i-1]
            trend[i] = 1 if c.iloc[i] > fu.iloc[i-1] else (0 if c.iloc[i] < fl.iloc[i-1] else trend[i-1])
        return pd.Series(trend, index=df.index)
    if name == "rsi2_connors": return state_machine((c > c.rolling(200).mean()) & (rsi(c, 2) < 10), (rsi(c, 2) > 70) | (c > c.rolling(5).mean()))
    if name == "bollinger_mr": m = c.rolling(20).mean(); s = c.rolling(20).std(); return state_machine(c < m-2*s, c > m)
    if name == "keltner_breakout": m = c.ewm(span=20, adjust=False).mean(); a = atr(df, 10); return state_machine(c > m+2*a, c < m)
    if name == "trend_plus_dip": # uptrend filter + RSI(14)<40 pullback entry, exit RSI>60
        return state_machine((c > c.rolling(100).mean()) & (rsi(c, 14) < 40), (rsi(c, 14) > 60) | (c < c.rolling(100).mean()))
    raise ValueError(name)

def run(df, pos):
    pos = pos.shift(1).fillna(0)                      # trade next bar
    ret = df.close.pct_change().fillna(0) * pos
    cost = pos.diff().abs().fillna(pos.abs()) * COST
    return ret - cost, pos

def stats(r, pos):
    r = r.dropna()
    if len(r) < 30: return None
    eq = (1+r).cumprod(); yrs = len(r)/365
    dd = (eq/eq.cummax()-1).min()
    sharpe = r.mean()/r.std()*np.sqrt(365) if r.std() > 0 else 0
    return dict(ret=100*(eq.iloc[-1]-1), cagr=100*(eq.iloc[-1]**(1/yrs)-1), sharpe=sharpe, maxdd=100*dd, expo=100*pos.mean(), trades=int((pos.diff().abs()>0).sum()//2))

names = ["buy_hold","tsmom_30","tsmom_90","tsmom_180","above_sma200","ema50_200","donchian_20_10","turtle_55_20","supertrend_10_3","rsi2_connors","bollinger_mr","keltner_breakout","trend_plus_dip"]
data = {s: load(s) for s in SYMS}
out = []
for n in names:
    rs, ps = [], []
    for s, df in data.items():
        r, p = run(df, strat(df, n)); rs.append(r); ps.append(p)
    R = pd.concat(rs, axis=1).dropna(how="all").fillna(0).mean(axis=1)   # equal-weight, daily rebalanced
    P = pd.concat(ps, axis=1).mean(axis=1)
    row = {"strategy": n}
    for lab, sl in (("FULL", slice(None)), ("TRAIN20-23", slice("2020", "2023")), ("TEST24-26", slice("2024", "2026"))):
        st = stats(R.loc[sl], P.loc[sl]); 
        if st: row.update({f"{lab}_cagr": st["cagr"], f"{lab}_sharpe": st["sharpe"], f"{lab}_dd": st["maxdd"]})
    row["expo"] = 100*P.mean(); out.append(row)
t = pd.DataFrame(out).round(1)
pd.set_option("display.width", 250); print(t.to_string(index=False))
t.to_csv("reports/strategies_daily.csv", index=False)
