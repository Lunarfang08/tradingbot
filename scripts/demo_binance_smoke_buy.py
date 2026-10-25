#!/usr/bin/env python3
"""Place one small Binance DEMO Spot market buy + TP, then print balances.

Proves API keys + demo-api connectivity. Fake money only.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.config_loader import load_binance, load_env, load_shared  # noqa: E402
from shared.safety import assert_demo_only  # noqa: E402
from binance.exchange import make_exchange  # noqa: E402


def main() -> int:
    load_env()
    shared = load_shared()
    cfg = load_binance()
    assert_demo_only(shared, cfg, "binance")
    if not shared.get("trading_enabled", False):
        print("FAIL: trading_enabled is false in config/shared.yaml")
        return 1

    symbol = (cfg.get("pairs") or ["ETH/USDT"])[0]
    min_n = float((cfg.get("position") or {}).get("min_notional_usdt", 12))
    max_n = float((cfg.get("position") or {}).get("max_notional_usdt", 30))
    notional = max(min_n, min(max_n, 15.0))

    ex = make_exchange(cfg)
    bal = ex.fetch_balance()
    free = float(bal.get("USDT", {}).get("free") or 0)
    print(f"Connected DEMO. USDT free={free:.2f}. Placing ~${notional:.2f} BUY {symbol}")
    if free < notional:
        print("FAIL: not enough USDT")
        return 1

    ticker = ex.fetch_ticker(symbol)
    price = float(ticker.get("last") or 0)
    amount = float(ex.amount_to_precision(symbol, notional / price))
    print(f"price={price} amount={amount}")

    order = ex.create_market_buy_order(symbol, amount)
    filled = float(order.get("filled") or amount)
    avg = float(order.get("average") or price)
    take = avg * 1.03
    print("BUY filled:", json.dumps({"id": order.get("id"), "filled": filled, "avg": avg}, default=str))

    try:
        bal_mid = ex.fetch_balance()
        free_base = float(bal_mid.get(base := symbol.split("/")[0], {}).get("free") or 0)
        sell_amt = float(ex.amount_to_precision(symbol, min(free_base, filled) * 0.999))
        tp = ex.create_order(symbol, "limit", "sell", sell_amt, take)
        print("TP limit sell:", tp.get("id"), "at", take, "qty", sell_amt)
    except Exception as exc:  # noqa: BLE001
        print("TP failed (buy still ok):", exc)

    bal2 = ex.fetch_balance()
    base = symbol.split("/")[0]
    print(
        "After:",
        f"USDT={float(bal2.get('USDT', {}).get('free') or 0):.2f}",
        f"{base}={float(bal2.get(base, {}).get('free') or 0)}",
    )
    print("OK — demo buy path works. Agents can learn once trades settle.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
