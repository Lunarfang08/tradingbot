"""Reject invalid or stale live candles before paying for analysis."""
import numpy as np
import pandas as pd


def candle_problem(df: pd.DataFrame, timeframe: str, *, now=None) -> str | None:
    if len(df) < 2 or not isinstance(df.index, pd.DatetimeIndex):
        return 'invalid_candle_index'
    if not df.index.is_monotonic_increasing or not df.index.is_unique:
        return 'unordered_candles'
    columns = ['open', 'high', 'low', 'close']
    if any(c not in df for c in columns):
        return 'missing_ohlc'
    try:
        values = df[columns].to_numpy(dtype=float)
        if not np.isfinite(values).all() or (values <= 0).any():
            return 'invalid_ohlc'
        if (df['high'] < df[['open', 'close', 'low']].max(axis=1)).any() or (df['low'] > df[['open', 'close', 'high']].min(axis=1)).any():
            return 'invalid_ohlc_range'
        index = df.index.tz_localize('UTC') if df.index.tz is None else df.index.tz_convert('UTC')
        current = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz='UTC')
        interval = pd.Timedelta(timeframe)
        if current.tzinfo is None:
            current = current.tz_localize('UTC')
        if index[-1] > current + pd.Timedelta(seconds=5):
            return 'future_candles'
        if current - index[-2] > interval * 2 + pd.Timedelta(seconds=15):
            return 'stale_candles'
    except (TypeError, ValueError):
        return 'invalid_candles'
    return None
