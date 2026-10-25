"""Binance Spot testnet bot entrypoint."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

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
from binance.exits import levels_for_long  # noqa: E402
from binance.portfolio import Portfolio  # noqa: E402

logger = logging.getLogger("binance.main")


def main() -> int:
    parser = argparse.ArgumentParser(description="Binance Spot testnet bot")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force-enable", action="store_true")
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--live-orders", action="store_true", help="Place real testnet orders")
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

    try:
        demo = bool(cfg.get("use_demo", False))
        mode_label = "demo" if demo else ("testnet" if cfg.get("use_testnet") else "LIVE")
        write_status("binance", state="starting", dry_run=dry_run, demo=demo, testnet=bool(cfg.get("use_testnet")))
        exchange = make_exchange(cfg)
        # Connectivity check
        balance = exchange.fetch_balance()
        free = float(balance.get("USDT", {}).get("free") or 0)
        notify.notify_status("Binance", f"Connected {mode_label}. USDT free≈{free:.2f}. dry_run={dry_run}")
        portfolio = Portfolio(exchange, cfg)
        pairs = cfg.get("pairs", ["BTC/USDT"])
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
            equity = portfolio.free_usdt()
            risk.reset_day_if_needed(equity)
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
                    notify.notify_entry("Binance", symbol=symbol, side="BUY", order_id=order.get("id"), price=price)
                    trade_log.log_trade(
                        asset=symbol,
                        direction="BUY",
                        stake=notional,
                        entry_price=price,
                        result="pending",
                        pnl=0,
                        reason=sig.reason,
                        bar_time=str(sig.bar_time),
                        extra={"order": order.get("id"), "stop": exits.stop, "take": exits.take},
                    )
                    # Place exit orders best-effort
                    try:
                        exchange.create_order(symbol, "limit", "sell", amount, exits.take)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("TP order failed: %s", exc)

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
