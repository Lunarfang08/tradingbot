"""Three analyst agents: technical (entry timing), fundamental (direction), sentiment (final check).

Each function returns a DataFrame indexed by the EUR/USD calendar with columns
direction (-1, 0, +1) and confidence (0..1). Everything is computed with trailing
windows only, so the value on day t uses data known on day t.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from agents.deep.data import ForexData

TRADING_DAYS_PER_YEAR = 252
TRADING_DAYS_PER_QUARTER = 63


def _frame(index: pd.Index, direction: pd.Series, confidence: pd.Series) -> pd.DataFrame:
    d = direction.reindex(index).fillna(0).astype(int)
    c = confidence.reindex(index).fillna(0.0).clip(0.0, 1.0)
    c = c.where(d != 0, 0.0)
    return pd.DataFrame({"direction": d, "confidence": c}, index=index)


def technical(close: pd.Series) -> pd.DataFrame:
    """Trend from EMA 20/50, confirmed by a 20-day breakout of support or resistance.

    Direction follows the EMA trend. Confidence is higher when the 20-day breakout agrees
    with the trend and when the EMAs are well separated relative to recent volatility.
    """
    ema_fast = close.ewm(span=20, adjust=False).mean()
    ema_slow = close.ewm(span=50, adjust=False).mean()
    diff = ema_fast - ema_slow
    trend = np.sign(diff)

    vol = close.diff().rolling(20).std()
    separation = (diff.abs() / (2.0 * vol)).clip(0.0, 1.0)

    prev_high = close.shift(1).rolling(20).max()
    prev_low = close.shift(1).rolling(20).min()
    breakout = pd.Series(0, index=close.index)
    breakout[close > prev_high] = 1
    breakout[close < prev_low] = -1

    confirmed = (breakout == trend).astype(float)
    conf = 0.5 + 0.25 * confirmed + 0.25 * separation
    return _frame(close.index, trend, conf)


def fundamental(data: ForexData) -> pd.DataFrame:
    """Two macro sub-signals, both lagged by publication (see agents/deep/data.py).

    Rate differential (Fed funds minus ECB deposit rate), change over one quarter:
      rising US rate advantage -> USD stronger -> EUR/USD short.
    Inflation differential (euro-area HICP minus US CPI, year over year), change over one quarter:
      rising euro-area inflation advantage -> ECB relatively hawkish -> EUR/USD long.

    The two sub-signals must agree for a directional view, otherwise the agent has no view.
    """
    idx = data.calendar

    rate_diff = data.fed_funds - data.ecb_depo
    d_rate = rate_diff - rate_diff.shift(TRADING_DAYS_PER_QUARTER)
    rate_dir = pd.Series(0, index=idx)
    rate_dir[d_rate.abs() >= 0.25] = -np.sign(d_rate[d_rate.abs() >= 0.25]).astype(int)
    rate_conf = 0.5 + 0.5 * (d_rate.abs() / 1.0).clip(0.0, 1.0)

    yoy_ez = data.ez_hicp / data.ez_hicp.shift(TRADING_DAYS_PER_YEAR) - 1.0
    yoy_us = data.us_cpi / data.us_cpi.shift(TRADING_DAYS_PER_YEAR) - 1.0
    infl_diff = (yoy_ez - yoy_us) * 100.0
    d_infl = infl_diff - infl_diff.shift(TRADING_DAYS_PER_QUARTER)
    infl_dir = pd.Series(0, index=idx)
    infl_dir[d_infl.abs() >= 0.5] = np.sign(d_infl[d_infl.abs() >= 0.5]).astype(int)
    infl_conf = 0.5 + 0.5 * (d_infl.abs() / 1.5).clip(0.0, 1.0)

    both = (rate_dir != 0) & (infl_dir != 0)
    agree = both & (rate_dir == infl_dir)
    conflict = both & (rate_dir != infl_dir)
    only_rate = (rate_dir != 0) & (infl_dir == 0)
    only_infl = (infl_dir != 0) & (rate_dir == 0)

    direction = pd.Series(0, index=idx)
    direction[agree | only_rate] = rate_dir[agree | only_rate]
    direction[only_infl] = infl_dir[only_infl]

    conf = pd.Series(0.0, index=idx)
    conf[agree] = np.minimum(1.0, (rate_conf[agree] + infl_conf[agree]) / 2.0 + 0.1)
    conf[only_rate] = rate_conf[only_rate]
    conf[only_infl] = infl_conf[only_infl]
    conf[conflict] = 0.0  # disagreement means no view
    return _frame(idx, direction, conf)


def sentiment(data: ForexData, window: int = 780, min_periods: int = 500) -> pd.DataFrame:
    """Contrarian positioning from CFTC non-commercial EURO FX net positions.

    The current net position is ranked against the trailing ~3 years. Extreme crowded
    longs (top 20%) give a short view; extreme crowded shorts (bottom 20%) give a long view.
    Between the extremes there is no view. Positions are lagged by publication.
    """
    idx = data.calendar
    net = data.cot_long - data.cot_short
    pct = net.rolling(window, min_periods=min_periods).rank(pct=True)

    direction = pd.Series(0, index=idx)
    direction[pct >= 0.8] = -1
    direction[pct <= 0.2] = 1

    conf = pd.Series(0.0, index=idx)
    high_extreme = pct >= 0.8
    low_extreme = pct <= 0.2
    conf[high_extreme] = (0.5 + (pct[high_extreme] - 0.8) * 2.5).clip(0.5, 1.0)
    conf[low_extreme] = (0.5 + (0.2 - pct[low_extreme]) * 2.5).clip(0.5, 1.0)
    return _frame(idx, direction, conf)
