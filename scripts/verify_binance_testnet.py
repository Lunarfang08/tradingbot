#!/usr/bin/env python3
"""Check Binance Spot Testnet API keys and print USDT balance."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.config_loader import load_binance, load_env, require_env  # noqa: E402
from binance.exchange import make_exchange  # noqa: E402


def main() -> int:
    load_env()
    require_env("BINANCE_API_KEY", "BINANCE_API_SECRET")
    cfg = load_binance()
    ex = make_exchange(cfg)
    bal = ex.fetch_balance()
    free = bal.get("USDT", {}).get("free")
    print("Binance testnet OK. USDT free:", free)
    ticker = ex.fetch_ticker("BTC/USDT")
    print("BTC/USDT last:", ticker.get("last"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
