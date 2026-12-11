"""Stop-loss / take-profit / trailing helpers for Spot."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ExitLevels:
    stop: float
    take: float


@dataclass
class PlacedExits:
    tp_id: str | None = None
    sl_id: str | None = None
    oco_id: str | None = None
    mode: str = "none"
    amount: float = 0.0
    stop: float = 0.0
    take: float = 0.0
    trail_stop: float | None = None


def levels_for_long(entry: float, cfg: dict) -> ExitLevels:
    exits = cfg.get("exits", {})
    sl_pct = float(exits.get("stop_loss_percent", 2.0)) / 100.0
    tp_pct = float(exits.get("take_profit_percent", 4.0)) / 100.0
    return ExitLevels(stop=entry * (1 - sl_pct), take=entry * (1 + tp_pct))


def stop_limit_price(stop: float, *, buffer_pct: float = 0.001) -> float:
    """Limit price slightly below stop for sell stop-limit."""
    return stop * (1 - buffer_pct)


def _free_base(exchange, symbol: str) -> float:
    base = symbol.split("/")[0]
    try:
        bal = exchange.fetch_balance()
        return float((bal.get(base) or {}).get("free") or 0)
    except Exception as exc:  # noqa: BLE001
        logger.debug("free base read failed: %s", exc)
        return 0.0


def _sellable_amount(exchange, symbol: str, wanted: float) -> float:
    """Cap sell size to free base (Spot locks qty on open sell orders)."""
    free = _free_base(exchange, symbol)
    raw = min(float(wanted), free)  # actual free balance already reflects fees
    if raw <= 0:
        return 0.0
    try:
        return float(exchange.amount_to_precision(symbol, raw))
    except Exception:  # noqa: BLE001
        return raw


def cancel_open_sells(exchange, symbol: str) -> int:
    """Cancel resting sell orders so base is free for a fresh SL/TP (demo desk only)."""
    n = 0
    try:
        opens = exchange.fetch_open_orders(symbol) or []
    except Exception as exc:  # noqa: BLE001
        logger.debug("fetch_open_orders before exits: %s", exc)
        return 0
    for od in opens:
        side = str(od.get("side") or "").lower()
        if side and side != "sell":
            continue
        oid = od.get("id")
        if not oid:
            continue
        try:
            exchange.cancel_order(str(oid), symbol)
            n += 1
        except Exception as exc:  # noqa: BLE001
            logger.debug("cancel sell %s: %s", oid, exc)
    if n:
        logger.info("Cancelled %s open sell(s) on %s before protective exits", n, symbol)
        time.sleep(0.35)
    return n


def place_protective_exits(
    exchange,
    symbol: str,
    amount: float,
    levels: ExitLevels,
    cfg: dict,
) -> PlacedExits:
    """Place protective exits after a long entry.

    Spot cannot rest a full-size LIMIT TP and STOP SL on the same qty without OCO —
    the first order locks the base and the second fails with insufficient balance.
    Strategy:
      1) Try OCO
      2) Else place SL only (desk TradeWatcher market-sells at TP and cancels SL)
      3) Else TP-only fallback
    """
    orders_cfg = cfg.get("orders", {}) or {}
    exit_type = str(orders_cfg.get("exit_type", "stop_limit")).lower()
    amount = float(amount)
    out = PlacedExits(amount=amount, stop=levels.stop, take=levels.take)

    if amount <= 0:
        return out

    # Free any leftover sells (e.g. prior TP that blocked SL)
    # Never cancel unrelated orders belonging to another position.
    amount = _sellable_amount(exchange, symbol, amount)
    out.amount = amount
    if amount <= 0:
        logger.warning("No free base to place exits on %s", symbol)
        return out

    # Prefer OCO when requested / default for spot
    if exit_type in {"oco", "stop_limit", "oco_stop_limit"}:
        try:
            limit_px = float(exchange.price_to_precision(symbol, levels.take))
            stop_px = float(exchange.price_to_precision(symbol, levels.stop))
            stop_limit = float(exchange.price_to_precision(symbol, stop_limit_price(levels.stop)))
            amt = float(exchange.amount_to_precision(symbol, amount))
            if hasattr(exchange, "create_oco_order"):
                oco = exchange.create_oco_order(symbol, "sell", amt, limit_px, stop_px, stop_limit)
            else:
                oco = exchange.create_order(
                    symbol,
                    "oco",
                    "sell",
                    amt,
                    limit_px,
                    {
                        "stopPrice": stop_px,
                        "stopLimitPrice": stop_limit,
                        "stopLimitTimeInForce": "GTC",
                    },
                )
            out.oco_id = str(oco.get("id") or oco.get("orderListId") or "")
            orders = oco.get("orders") or oco.get("info", {}).get("orderReports") or []
            for od in orders:
                otype = str(od.get("type") or od.get("orderType") or "").lower()
                oid = str(od.get("orderId") or od.get("id") or "")
                if "limit" in otype and "stop" not in otype:
                    out.tp_id = oid or out.tp_id
                if "stop" in otype:
                    out.sl_id = oid or out.sl_id
            out.mode = "oco"
            logger.info("Placed OCO exits %s TP=%s SL=%s amt=%s", symbol, levels.take, levels.stop, amt)
            return out
        except Exception as exc:  # noqa: BLE001
            logger.warning("OCO place failed (%s) — placing SL-only (watcher handles TP)", exc)

    # Spot without OCO: SL first (locks base once). TP via TradeWatcher.
    amt = _sellable_amount(exchange, symbol, amount)
    out.amount = amt
    if amt <= 0:
        return out

    try:
        stop_px = float(exchange.price_to_precision(symbol, levels.stop))
        sl_limit = float(exchange.price_to_precision(symbol, stop_limit_price(levels.stop)))
        params = {"stopPrice": stop_px}
        sl = exchange.create_order(symbol, "STOP_LOSS_LIMIT", "sell", amt, sl_limit, params)
        out.sl_id = str(sl.get("id") or "")
        out.mode = "sl_watcher_tp"
        logger.info(
            "Placed SL-only %s stop=%s amt=%s (TP via watcher @ %s)",
            symbol,
            levels.stop,
            amt,
            levels.take,
        )
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("SL stop-limit failed (%s) — trying STOP_MARKET params", exc)
        try:
            sl = exchange.create_order(
                symbol,
                "market",
                "sell",
                amt,
                None,
                {"stopPrice": levels.stop, "type": "STOP_LOSS"},
            )
            out.sl_id = str(sl.get("id") or "")
            out.mode = "sl_watcher_tp"
            return out
        except Exception as exc2:  # noqa: BLE001
            logger.warning("SL placement failed: %s", exc2)

    # Last resort: resting TP limit (watcher still handles SL via price)
    try:
        amt = _sellable_amount(exchange, symbol, amount)
        if amt <= 0:
            out.mode = "none"
            return out
        tp = exchange.create_order(symbol, "limit", "sell", amt, levels.take)
        out.tp_id = str(tp.get("id") or "")
        out.amount = amt
        out.mode = "tp_only"
        logger.info("Placed TP-only fallback %s take=%s amt=%s", symbol, levels.take, amt)
    except Exception as exc:  # noqa: BLE001
        logger.warning("TP limit failed: %s", exc)
        out.mode = "none"
    return out


def update_trailing_stop(
    exchange,
    symbol: str,
    amount: float,
    entry: float,
    last_price: float,
    cfg: dict,
    state: dict[str, Any],
) -> dict[str, Any]:
    """Move stop up for longs when trailing enabled. state holds trail_stop / sl_id."""
    exits = cfg.get("exits", {}) or {}
    if not bool(exits.get("trailing_stop_enabled", False)):
        return state
    trail_pct = float(exits.get("trailing_stop_percent", 1.0)) / 100.0
    new_stop = last_price * (1 - trail_pct)
    # Never loosen below entry risk floor from initial SL
    initial = levels_for_long(entry, cfg)
    new_stop = max(new_stop, initial.stop)
    prev = float(state.get("trail_stop") or 0)
    if new_stop <= prev + 1e-12:
        return state

    # Cancel old SL and replace
    old_sl = state.get("sl_id")
    if old_sl:
        try:
            exchange.cancel_order(str(old_sl), symbol)
        except Exception as exc:  # noqa: BLE001
            logger.debug("cancel old trail SL: %s", exc)
    try:
        stop_px = float(exchange.price_to_precision(symbol, new_stop))
        sl_limit = float(exchange.price_to_precision(symbol, stop_limit_price(new_stop)))
        sl = exchange.create_order(
            symbol, "STOP_LOSS_LIMIT", "sell", amount, sl_limit, {"stopPrice": stop_px}
        )
        state["sl_id"] = str(sl.get("id") or "")
        state["trail_stop"] = new_stop
        logger.info("Trailing stop updated %s → %.6f", symbol, new_stop)
    except Exception as exc:  # noqa: BLE001
        logger.warning("trailing stop update failed: %s", exc)
    return state


def reconcile_open_orders(exchange, symbol: str) -> list[dict[str, Any]]:
    """Fetch open orders for symbol after reconnect."""
    try:
        return list(exchange.fetch_open_orders(symbol) or [])
    except Exception as exc:  # noqa: BLE001
        logger.warning("reconcile open orders failed %s: %s", symbol, exc)
        return []
