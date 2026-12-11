"""Past + present multi-timeframe trend features for a 1-minute price series (no look-ahead:
row t uses only bars <= t). Used by the Trend Predictor to estimate P(next 1m closes up)."""
from __future__ import annotations
import numpy as np
import pandas as pd

LAGS = (1, 2, 3, 5, 10, 15, 30, 60, 120, 180)      # minutes of PAST trend (up to 3 hours)
MAX_LOOKBACK = 190                                   # closed bars needed live (history seed gives ~196)


def _rsi(c: pd.Series, n: int) -> pd.Series:
    d = c.diff(); u = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean(); v = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + u / v.replace(0, np.nan))


def build(df: pd.DataFrame) -> pd.DataFrame:
    c = df["close"].astype(float)
    f = pd.DataFrame(index=df.index)
    r1 = np.log(c).diff()
    for k in LAGS:                                   # past trend over several horizons
        f[f"ret_{k}"] = np.log(c).diff(k)
    vol = r1.rolling(60).std()
    f["vol_60"] = vol
    f["vol_ratio"] = r1.rolling(10).std() / vol.replace(0, np.nan)
    for k in (10, 30, 60, 180):                      # PRESENT position vs moving averages (trend-normalised)
        ema = c.ewm(span=k, adjust=False).mean()
        f[f"dist_ema_{k}"] = (c - ema) / (vol * c).replace(0, np.nan)
    f["ema_slope_30"] = c.ewm(span=30, adjust=False).mean().pct_change(5) / vol.replace(0, np.nan)
    f["ema_slope_120"] = c.ewm(span=120, adjust=False).mean().pct_change(15) / vol.replace(0, np.nan)
    f["rsi_7"] = _rsi(c, 7); f["rsi_14"] = _rsi(c, 14)
    bb_m, bb_s = c.rolling(20).mean(), c.rolling(20).std()
    f["bb_pos"] = (c - bb_m) / bb_s.replace(0, np.nan)
    hi, lo = df["high"].rolling(60).max(), df["low"].rolling(60).min()
    f["range_pos_60"] = (c - lo) / (hi - lo).replace(0, np.nan)
    f["body"] = (df["close"] - df["open"]) / (df["high"] - df["low"]).replace(0, np.nan)
    f["consec_up"] = (r1 > 0).astype(int).groupby((r1 <= 0).cumsum()).cumsum()
    f["consec_dn"] = (r1 < 0).astype(int).groupby((r1 >= 0).cumsum()).cumsum()
    # trend agreement across horizons (past vs present alignment)
    f["trend_align"] = sum(np.sign(f[f"ret_{k}"]) for k in (5, 15, 60, 180))
    idx = df.index
    f["hour_sin"] = np.sin(2 * np.pi * idx.hour / 24); f["hour_cos"] = np.cos(2 * np.pi * idx.hour / 24)
    return f.replace([np.inf, -np.inf], np.nan)
