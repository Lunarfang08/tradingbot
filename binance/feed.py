"""Binance testnet OHLCV feed with multi-timeframe cache."""

from __future__ import annotations

import logging
import time
from typing import Any

import pandas as pd

from binance.exchange import fetch_ohlcv_df

logger = logging.getLogger(__name__)


class BinanceFeed:
    def __init__(self, exchange, cache_ttl_seconds: float = 5.0):
        self.exchange = exchange
        self.cache_ttl = cache_ttl_seconds
        self._cache: dict[tuple[str, str], tuple[float, pd.DataFrame]] = {}

    def get_ohlcv(self, symbol: str, timeframe: str = "1m", limit: int = 200) -> pd.DataFrame:
        key = (symbol, timeframe)
        now = time.time()
        hit = self._cache.get(key)
        if hit and now - hit[0] < self.cache_ttl:
            return hit[1].copy()
        df = fetch_ohlcv_df(self.exchange, symbol, timeframe, limit=limit)
        self._cache[key] = (now, df)
        return df.copy()

    def multi_tf(self, symbol: str, timeframes: list[str] | None = None, limit: int = 200) -> dict[str, pd.DataFrame]:
        tfs = timeframes or ["1m", "5m", "15m"]
        return {tf: self.get_ohlcv(symbol, tf, limit=limit) for tf in tfs}
