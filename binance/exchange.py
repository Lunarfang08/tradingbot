"""Binance Spot via ccxt (demo.binance.com by default; testnet optional)."""

from __future__ import annotations

import logging
import os
from typing import Any

import ccxt
import pandas as pd

logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def make_exchange(cfg: dict[str, Any]) -> ccxt.binance:
    # Demo Trading (demo.binance.com) ≠ classic Spot Testnet (testnet.binance.vision)
    use_demo = bool(cfg.get("use_demo", False)) or _env_bool("BINANCE_USE_DEMO", False)
    use_testnet = bool(cfg.get("use_testnet", False)) or _env_bool("BINANCE_USE_TESTNET", False)
    if use_demo and use_testnet:
        raise RuntimeError("Set only one of BINANCE_USE_DEMO / BINANCE_USE_TESTNET (not both)")

    api_key = os.getenv("BINANCE_API_KEY", "")
    secret = os.getenv("BINANCE_API_SECRET", "")
    if not api_key or not secret:
        raise RuntimeError("BINANCE_API_KEY / BINANCE_API_SECRET missing in .env")

    exchange = ccxt.binance(
        {
            "apiKey": api_key,
            "secret": secret,
            "enableRateLimit": True,
            # Demo API is often slow from home networks; default 10s caused timeouts.
            "timeout": 30000,
            "options": {"defaultType": "spot"},
        }
    )
    if use_demo:
        exchange.enable_demo_trading(True)
        logger.info("Binance Spot DEMO TRADING enabled (demo-api.binance.com)")
    elif use_testnet:
        exchange.set_sandbox_mode(True)
        logger.info("Binance Spot TESTNET enabled (testnet.binance.vision)")
    else:
        raise RuntimeError("This bot requires Binance demo/testnet; refusing a live endpoint")
    from shared.safety import assert_demo_exchange
    assert_demo_exchange(exchange)
    return exchange


def fetch_ohlcv_df(exchange: ccxt.Exchange, symbol: str, timeframe: str, limit: int = 200) -> pd.DataFrame:
    raw = exchange.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    df = pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    return df.set_index("timestamp")
