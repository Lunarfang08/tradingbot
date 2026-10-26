"""Binance Spot testnet/demo bot entrypoint."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import assert_trading_enabled, load_binance, load_env, load_shared, require_env  # noqa: E402
from shared.logging_utils import TradeLogger, setup_logging  # noqa: E402
from shared.risk import RiskManager  # noqa: E402
from shared.runtime_status import write_status  # noqa: E402
from shared.safety import assert_demo_only  # noqa: E402
from shared.signals import Side, evaluate  # noqa: E402
from shared.telegram_notify import TelegramNotifier  # noqa: E402

from binance.exchange import fetch_ohlcv_df, make_exchange  # noqa: E402
from binance.exits import (  # noqa: E402
    levels_for_long,
    place_protective_exits,
    reconcile_open_orders,
    update_trailing_stop,
)
from binance.portfolio import Portfolio  # noqa: E402

logger = logging.getLogger("binance.main")


def _manage_open_positions(
    exchange,
    cfg: dict,
    open_meta: dict[str, dict[str, Any]],
    notify: TelegramNotifier,
    risk: RiskManager,
    trade_log: TradeLogger,
) -> None:
    """Reconcile fills / trailing for tracked positions."""
    for symbol, meta in list(open_meta.items()):
        try:
            ticker = exchange.fetch_ticker(symbol)
            price = float(ticker.get("last") or 0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("ticker %s: %s", symbol, exc)
            continue

        # Trailing
        if bool(cfg.get("exits", {}).get("trailing_stop_enabled", False)):
            open_meta[symbol] = update_trailing_stop(
                exchange,
                symbol,
                float(meta.get("amount") or 0),
                float(meta.get("entry") or price),
                price,
                cfg,
                meta,
            )

        entry = float(meta.get("entry") or 0)
        amount = float(meta.get("amount") or 0)
        stop = float(meta.get("stop") or 0)
        take = float(meta.get("take") or 0)
        base = symbol.split("/")[0] if "/" in symbol else symbol
        try:
            bal = exchange.fetch_balance()
            free_base = float(bal.get(base, {}).get("free") or 0)
        except Exception:  # noqa: BLE001
            free_base = amount

        # TP/SL filled when base nearly gone
        if amount > 0 and free_base <= max(amount * 0.05, 1e-12):
            exit_price = price
            result = "win" if (entry <= 0 or exit_price >= entry) else "loss"
            pnl = (exit_price - entry) * amount if entry and amount else 0.0
            risk.record_result(pnl)
            notify.notify_exit("Binance", symbol=symbol, result=result, pnl=round(pnl, 4), price=exit_price)
            trade_log.log_trade(
                asset=symbol,
                direction="SELL",
                stake=entry * amount,
                entry_price=entry,
                result=result,
                pnl=pnl,
                reason="exit_fill",
                extra={"stop": stop, "take": take},
            )
            del open_meta[symbol]
            continue

        # Software stop if exchange SL missing
        if stop and price <= stop and free_base > 0:
            try:
                sell_amt = float(exchange.amount_to_precision(symbol, min(free_base, amount)))
                if sell_amt > 0:
                    exchange.create_market_sell_order(symbol, sell_amt)
                pnl = (price - entry) * sell_amt if entry else 0.0
                risk.record_result(pnl)
                notify.notify_exit("Binance", symbol=symbol, result="loss", pnl=round(pnl, 4), price=price)
                trade_log.log_trade(
                    asset=symbol,
                    direction="SELL",
                    stake=entry * sell_amt,
                    entry_price=entry,
                    result="loss",
                    pnl=pnl,
                    reason="soft_stop",
                )
                del open_meta[symbol]
            except Exception as exc:  # noqa: BLE001
                logger.warning("soft SL sell failed: %s", exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Binance Spot testnet bot")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force-enable", action="store_true")
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--live-orders", action="store_true", help="Place real testnet/demo orders")
    args = parser.parse_args()
    dry_run = not args.live_orders

    load_env()
    setup_logging(os.getenv("LOG_LEVEL", "INFO"))
    require_env("BINANCE_API_KEY", "BINANCE_API_SECRET", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
    shared = load_shared()
    cfg = load_binance()
    assert_demo_only(shared, cfg, "binance")
    if not dry_run:
        assert_trading_enabled(shared, force=args.force_enable)

    notify = TelegramNotifier(
        os.getenv("TELEGRAM_BOT_TOKEN"),
        os.getenv("TELEGRAM_CHAT_ID"),
        enabled=bool(shared.get("telegram", {}).get("enabled", True)),
    )
    trade_log = TradeLogger("binance")
    risk = RiskManager(cfg.get("risk", {}), shared)
    open_meta: dict[str, dict[str, Any]] = {}

    try:
        demo = bool(cfg.get("use_demo", False))
        mode_label = "demo" if demo else ("testnet" if cfg.get("use_testnet") else "LIVE")
        write_status("binance", state="starting", dry_run=dry_run, demo=demo, testnet=bool(cfg.get("use_testnet")))
        exchange = make_exchange(cfg)
        # Connectivity + reconcile open orders
        balance = exchange.fetch_balance()
        free = float(balance.get("USDT", {}).get("free") or 0)
        pairs = cfg.get("pairs", ["BTC/USDT"])
        for symbol in pairs:
            ods = reconcile_open_orders(exchange, symbol)
            if ods:
                logger.info("Reconciled %s open orders on %s", len(ods), symbol)
        notify.notify_status("Binance", f"Connected {mode_label}. USDT free≈{free:.2f}. dry_run={dry_run}")
        portfolio = Portfolio(exchange, cfg)
        timeframe = cfg.get("timeframe", "15m")
        max_open = int(cfg.get("risk", {}).get("max_open_positions", 2))
        write_status(
            "binance",
            state="running",
            dry_run=dry_run,
            demo=demo,
            testnet=bool(cfg.get("use_testnet")),
            free_usdt=free,
            pairs=pairs,
        )

        while True:
            shared = load_shared()
            risk.shared_cfg = shared
            if shared.get("emergency_stop"):
                logger.warning("emergency_stop — halting Binance")
                write_status("binance", state="emergency_stop")
                break

            equity = portfolio.free_usdt()
            risk.reset_day_if_needed(equity)

            if not dry_run and open_meta:
                _manage_open_positions(exchange, cfg, open_meta, notify, risk, trade_log)

            for symbol in pairs:
                df = fetch_ohlcv_df(exchange, symbol, timeframe, limit=200)
                closed = df.iloc[:-1]
                sig = evaluate(closed, cfg.get("strategy", {}), binary=False)
                write_status(
                    "binance",
                    state="running",
                    dry_run=dry_run,
                    testnet=True,
                    free_usdt=equity,
                    last_signal={
                        "asset": symbol,
                        "side": sig.side.value,
                        "reason": sig.reason,
                        "rsi": sig.rsi,
                    },
                )
                key = f"{symbol}:{sig.bar_time}:{sig.side.value}"
                if sig.side != Side.BUY:
                    logger.info("%s signal=%s (%s)", symbol, sig.side.value, sig.reason)
                    continue
                if portfolio.seen_bar(key):
                    continue
                if symbol in open_meta:
                    logger.info("%s already open — skip", symbol)
                    continue

                decision = risk.allow_trade(equity=equity)
                if not decision.allowed:
                    notify.notify_limit("Binance", f"{symbol}: {decision.reason}")
                    continue
                if portfolio.open_positions_count(pairs) >= max_open:
                    logger.info("Max open positions reached")
                    continue

                notional = portfolio.position_notional(equity)
                price = float(closed.iloc[-1]["close"])
                amount = notional / price if price > 0 else 0
                exits = levels_for_long(price, cfg)

                if dry_run or amount <= 0:
                    logger.info(
                        "DRY-RUN BUY %s amount≈%.6f notional≈%.2f SL=%.2f TP=%.2f",
                        symbol,
                        amount,
                        notional,
                        exits.stop,
                        exits.take,
                    )
                    notify.notify_entry(
                        "Binance",
                        symbol=symbol,
                        side="BUY",
                        dry_run=True,
                        price=price,
                        stop=exits.stop,
                        take=exits.take,
                    )
                    trade_log.log_trade(
                        asset=symbol,
                        direction="BUY",
                        stake=notional,
                        entry_price=price,
                        result="invalid",
                        pnl=0,
                        reason=sig.reason,
                        bar_time=str(sig.bar_time),
                        extra={"dry_run": True, "stop": exits.stop, "take": exits.take},
                    )
                else:
                    order = exchange.create_market_buy_order(symbol, amount)
                    filled = float(order.get("filled") or amount)
                    avg = float(order.get("average") or price)
                    try:
                        base = symbol.split("/")[0]
                        bal2 = exchange.fetch_balance()
                        free_base = float(bal2.get(base, {}).get("free") or 0)
                        sell_amt = float(exchange.amount_to_precision(symbol, min(free_base, filled) * 0.999))
                    except Exception:  # noqa: BLE001
                        sell_amt = filled
                    levels = levels_for_long(avg, cfg)
                    placed = place_protective_exits(exchange, symbol, sell_amt, levels, cfg)
                    open_meta[symbol] = {
                        "entry": avg,
                        "amount": sell_amt,
                        "stop": levels.stop,
                        "take": levels.take,
                        "tp_id": placed.tp_id,
                        "sl_id": placed.sl_id,
                        "oco_id": placed.oco_id,
                        "trail_stop": levels.stop,
                    }
                    notify.notify_entry(
                        "Binance",
                        symbol=symbol,
                        side="BUY",
                        order_id=order.get("id"),
                        price=avg,
                        stop=levels.stop,
                        take=levels.take,
                        exits=placed.mode,
                    )
                    trade_log.log_trade(
                        asset=symbol,
                        direction="BUY",
                        stake=notional,
                        entry_price=avg,
                        result="pending",
                        pnl=0,
                        reason=sig.reason,
                        bar_time=str(sig.bar_time),
                        extra={
                            "order": order.get("id"),
                            "stop": levels.stop,
                            "take": levels.take,
                            "tp_id": placed.tp_id,
                            "sl_id": placed.sl_id,
                            "exit_mode": placed.mode,
                        },
                    )

            if args.once:
                break
            time.sleep(30)
        return 0
    except Exception as exc:  # noqa: BLE001
        logger.exception("Binance bot failed")
        write_status("binance", state="error", error=str(exc))
        notify.notify_error("Binance", str(exc))
        return 1
    finally:
        write_status("binance", state="stopped")


if __name__ == "__main__":
    raise SystemExit(main())
