"""Daily trend-regime score ("market goes up or down") from literature-standard trend rules.

Votes (each 1 = bullish): TSMOM 30d, TSMOM 90d, EMA50>EMA200, Donchian 20/10 state, Turtle 55/20 state,
Keltner(20,10,2) breakout state, SuperTrend(10,3). Score = share of bullish votes in [0,1].
Evidence: scripts/research_strategies_daily.py (7 coins, 2020-2026, costs included).
Signals are computed on COMPLETED daily bars only (drop today's forming bar) -> no look-ahead.
"""
from __future__ import annotations
import numpy as np
import pandas as pd


def _atr(df: pd.DataFrame, n: int) -> pd.Series:
    c = df["close"]
    tr = pd.concat([df["high"] - df["low"], (df["high"] - c.shift()).abs(), (df["low"] - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _state(entry: pd.Series, exit_: pd.Series) -> pd.Series:
    e, x = entry.fillna(False).to_numpy(), exit_.fillna(False).to_numpy()
    pos, p = np.zeros(len(e)), 0
    for i in range(len(e)):
        if p == 0 and e[i]:
            p = 1
        elif p == 1 and x[i]:
            p = 0
        pos[i] = p
    return pd.Series(pos, index=entry.index)


def _supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> pd.Series:
    c = df["close"]
    a = _atr(df, n)
    hl = (df["high"] + df["low"]) / 2
    ub, lb = hl + mult * a, hl - mult * a
    fu, fl = ub.copy(), lb.copy()
    trend = np.ones(len(df))
    for i in range(1, len(df)):
        fu.iloc[i] = ub.iloc[i] if (ub.iloc[i] < fu.iloc[i - 1] or c.iloc[i - 1] > fu.iloc[i - 1]) else fu.iloc[i - 1]
        fl.iloc[i] = lb.iloc[i] if (lb.iloc[i] > fl.iloc[i - 1] or c.iloc[i - 1] < fl.iloc[i - 1]) else fl.iloc[i - 1]
        trend[i] = 1 if c.iloc[i] > fu.iloc[i - 1] else (0 if c.iloc[i] < fl.iloc[i - 1] else trend[i - 1])
    return pd.Series(trend, index=df.index)


def regime_votes(daily: pd.DataFrame) -> pd.DataFrame:
    """daily: columns open/high/low/close, ascending, COMPLETED bars only. Returns 0/1 vote columns."""
    c = daily["close"]
    v = pd.DataFrame(index=daily.index)
    v["tsmom30"] = (c.pct_change(30) > 0).astype(float)
    v["tsmom90"] = (c.pct_change(90) > 0).astype(float)
    v["ema50_200"] = (c.ewm(span=50, adjust=False).mean() > c.ewm(span=200, adjust=False).mean()).astype(float)
    v["donchian"] = _state(c > daily["high"].rolling(20).max().shift(1), c < daily["low"].rolling(10).min().shift(1))
    v["turtle"] = _state(c > daily["high"].rolling(55).max().shift(1), c < daily["low"].rolling(20).min().shift(1))
    m = c.ewm(span=20, adjust=False).mean()
    v["keltner"] = _state(c > m + 2 * _atr(daily, 10), c < m)
    v["supertrend"] = _supertrend(daily)
    return v


def regime_score(daily: pd.DataFrame) -> pd.Series:
    return regime_votes(daily).mean(axis=1)
