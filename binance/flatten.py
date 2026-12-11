"""Emergency flatten helpers for Binance Spot demo (long-only)."""

from __future__ import annotations

import logging
from typing import Any

from binance.exits import cancel_open_sells

logger = logging.getLogger(__name__)


def flatten_symbol(exchange, symbol: str, amount: float | None = None) -> dict[str, Any]:
    """Cancel resting sells and market-sell free base for ``symbol``."""
    out: dict[str, Any] = {"symbol": symbol, "cancelled": 0, "sold": 0.0, "ok": False, "error": None}
    try:
        out["cancelled"] = int(cancel_open_sells(exchange, symbol) or 0)
        base = symbol.split("/")[0]
        bal = exchange.fetch_balance()
        free = float((bal.get(base) or {}).get("free") or 0)
        if amount is not None and amount > 0:
            free = min(free, float(amount))
        if free <= 0:
            out["ok"] = True
            out["error"] = "nothing_to_sell"
            return out
        sell_amt = float(exchange.amount_to_precision(symbol, free))
        if sell_amt <= 0:
            out["ok"] = True
            out["error"] = "dust"
            return out
        od = exchange.create_market_sell_order(symbol, sell_amt)
        filled = float(od.get("filled") or 0)
        out["sold"] = filled
        out["broker_order_id"] = od.get("id")
        out["ok"] = filled >= sell_amt * 0.99
        if not out["ok"]:
            out["error"] = "partial_or_unconfirmed"
        return out
    except Exception as exc:  # noqa: BLE001
        logger.exception("flatten_symbol %s failed: %s", symbol, exc)
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out


def flatten_open_from_ledger(exchange, ledger, platform: str = "binance") -> list[dict[str, Any]]:
    """Flatten every non-dry open trade recorded for the platform."""
    results: list[dict[str, Any]] = []
    opens = ledger.list_open_trades(platform, exclude_dry_run=True) or []
    seen: set[str] = set()
    for row in opens:
        asset = str(row.get("asset") or "")
        if not asset or asset in seen:
            continue
        seen.add(asset)
        amt = row.get("amount") or row.get("stake")
        try:
            amt_f = float(amt) if amt is not None else None
        except (TypeError, ValueError):
            amt_f = None
        results.append(flatten_symbol(exchange, asset, amt_f))
    return results


def emergency_flatten_binance() -> dict[str, Any]:
    """Load demo exchange from config and flatten known + configured symbols."""
    from shared.config_loader import load_binance, load_yaml
    from shared.ledger import Ledger
    from binance.exchange import make_exchange
    from pathlib import Path

    cfg = load_binance()
    agents = load_yaml("config/agents.yaml")
    desk = (agents.get("platforms") or {}).get("binance") or {}
    symbols = list(desk.get("assets") or cfg.get("symbols") or ["BTC/USDT", "ETH/USDT"])
    exchange = make_exchange(cfg)
    root = Path(__file__).resolve().parents[1]
    ledger = Ledger(root / "logs" / "ledger.db")
    from_ledger = flatten_open_from_ledger(exchange, ledger)
    done = {r["symbol"] for r in from_ledger}
    extra = []
    for sym in symbols:
        if sym in done:
            continue
        extra.append(flatten_symbol(exchange, sym))
    return {
        "ok": all(r.get("ok") for r in from_ledger + extra) if (from_ledger or extra) else True,
        "from_ledger": from_ledger,
        "extra_symbols": extra,
    }
