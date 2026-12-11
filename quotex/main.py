"""Quotex bot entrypoint — demo first, dry-run by default."""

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

from shared.config_loader import (  # noqa: E402
    assert_trading_enabled,
    load_env,
    load_quotex,
    load_shared,
    require_env,
)
from shared.logging_utils import TradeLogger, setup_logging  # noqa: E402
from shared.risk import RiskManager  # noqa: E402
from shared.runtime_status import write_status  # noqa: E402
from shared.safety import assert_demo_only  # noqa: E402
from shared.signals import Side, evaluate  # noqa: E402
from shared.telegram_notify import TelegramNotifier  # noqa: E402

from quotex.browser_session import QuotexSession, credentials_from_env  # noqa: E402
from quotex.executor import QuotexExecutor  # noqa: E402
from quotex.feed import QuotexFeed  # noqa: E402
from quotex.market_data import CandleStore, QuotexMarketData  # noqa: E402
from quotex.martingale import Martingale  # noqa: E402

logger = logging.getLogger("quotex.main")


def build_notifier(shared: dict) -> TelegramNotifier:
    tg = shared.get("telegram", {})
    return TelegramNotifier(
        token=os.getenv("TELEGRAM_BOT_TOKEN"),
        chat_id=os.getenv("TELEGRAM_CHAT_ID"),
        enabled=bool(tg.get("enabled", True)),
    )


def _session_alive(session: QuotexSession | None) -> bool:
    if session is None or session.page is None:
        return False
    try:
        return session._looks_logged_in()
    except Exception:  # noqa: BLE001
        return False


def run_loop(
    *,
    force_enable: bool = False,
    once: bool = False,
    skip_browser: bool = False,
    candles_csv: str | None = None,
    candles_asset: str | None = None,
    live_orders: bool = False,
) -> int:
    load_env()
    shared = load_shared()
    cfg = load_quotex()
    assert_demo_only(shared, cfg, "quotex")
    if live_orders:
        # Demo orders only — still blocked from real by assert_demo_only
        cfg["dry_run"] = False

    setup_logging(os.getenv("LOG_LEVEL", "INFO"))
    require_env("QUOTEX_EMAIL", "QUOTEX_PASSWORD", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

    if not cfg.get("dry_run", True):
        assert_trading_enabled(shared, force=force_enable)

    notify = build_notifier(shared)
    trade_log = TradeLogger("quotex")
    risk = RiskManager(cfg.get("risk", {}), shared)
    stake_base = float(cfg.get("stake", {}).get("fixed_amount", 2.0))
    mg = Martingale(
        enabled=bool(cfg.get("risk", {}).get("martingale_enabled", False)),
        max_steps=int(cfg.get("risk", {}).get("martingale_max_steps", 3)),
        multiplier=float(cfg.get("risk", {}).get("martingale_multiplier", 2.0)),
        base_stake=stake_base,
    )

    store = CandleStore()
    if candles_csv:
        asset = candles_asset or cfg.get("assets", ["EURUSD"])[0]
        store.load_csv(asset, candles_csv)
        logger.info("Loaded candles for %s from %s", asset, candles_csv)

    session = None
    feed: QuotexFeed | None = None
    market = None
    executor = None
    reconnect_attempts = 0
    max_reconnect = int(cfg.get("session", {}).get("max_reconnect_attempts", 5))
    auto_reconnect = bool(cfg.get("session", {}).get("auto_reconnect", True))

    write_status(
        "quotex",
        state="starting",
        mode=cfg.get("account_mode", "demo"),
        dry_run=bool(cfg.get("dry_run", True)),
        skip_browser=skip_browser,
    )
    try:
        if not skip_browser:
            email, password = credentials_from_env()
            session = QuotexSession(cfg, email, password)
            page = session.start()
            market = QuotexMarketData(page, cfg, store=store)
            feed = QuotexFeed(page, store=store)
            feed.attach(soft_refresh=True)
            executor = QuotexExecutor(page, cfg, market_data=market, feed=feed)
            notify.notify_status(
                "Quotex",
                f"Session started (demo). dry_run={cfg.get('dry_run', True)} feed=on",
            )
        else:
            logger.info("skip_browser=True — signal/risk loop only")
            notify.notify_status("Quotex", "Started in skip-browser mode")

        assets = cfg.get("assets", ["EURUSD"])
        poll = float(cfg.get("loop", {}).get("poll_seconds", 15))
        min_candles = int(cfg.get("loop", {}).get("min_candles", 60))
        min_payout = float(cfg.get("payout_filter", {}).get("min_payout_percent", 80))
        payout_filter_on = bool(cfg.get("payout_filter", {}).get("enabled", True))
        seen: set[str] = set()
        write_status(
            "quotex",
            state="running",
            mode=cfg.get("account_mode", "demo"),
            dry_run=bool(cfg.get("dry_run", True)),
            skip_browser=skip_browser,
            assets=assets,
        )

        while True:
            shared = load_shared()
            risk.shared_cfg = shared
            if shared.get("emergency_stop"):
                logger.warning("emergency_stop — halting Quotex")
                write_status("quotex", state="emergency_stop")
                break

            # Reconnect if session dropped
            if session is not None and auto_reconnect and not _session_alive(session):
                if reconnect_attempts >= max_reconnect:
                    raise RuntimeError(f"Quotex reconnect exhausted ({max_reconnect})")
                reconnect_attempts += 1
                logger.warning("Session lost — reconnect attempt %s/%s", reconnect_attempts, max_reconnect)
                page = session.reconnect()
                market = QuotexMarketData(page, cfg, store=store)
                if feed is None:
                    feed = QuotexFeed(page, store=store)
                    feed.attach(soft_refresh=True)
                else:
                    feed.rebind(page, soft_refresh=True)
                executor = QuotexExecutor(page, cfg, market_data=market, feed=feed)
                notify.notify_status("Quotex", f"Reconnected attempt={reconnect_attempts}")

            for asset in assets:
                if feed is not None:
                    feed.poll_dom_fallback(asset)

                df = store.get(asset, min_bars=min_candles)
                if df is None:
                    logger.warning(
                        "No candle data for %s yet (need ≥%s bars). "
                        "Pass --candles-csv, or wait for WS/DOM feed.",
                        asset,
                        min_candles,
                    )
                    write_status(
                        "quotex",
                        state="waiting_candles",
                        asset=asset,
                        dry_run=bool(cfg.get("dry_run", True)),
                        ws_frames=feed.ws_frame_count if feed else 0,
                    )
                    continue

                reconnect_attempts = 0  # healthy data path
                closed = df.iloc[:-1] if len(df) > min_candles else df
                sig = evaluate(closed, cfg.get("strategy", {}), binary=True)
                write_status(
                    "quotex",
                    state="running",
                    dry_run=bool(cfg.get("dry_run", True)),
                    last_signal={
                        "asset": asset,
                        "side": sig.side.value,
                        "reason": sig.reason,
                        "rsi": sig.rsi,
                        "bar_time": str(sig.bar_time),
                    },
                )
                bar_key = f"{asset}:{sig.bar_time}:{sig.side.value}"
                if sig.side == Side.FLAT:
                    logger.info("%s signal=FLAT (%s)", asset, sig.reason)
                    continue
                if bar_key in seen:
                    continue
                seen.add(bar_key)

                payout = None
                if market is not None:
                    market.select_asset(asset)
                    payout = market.read_payout_percent()
                # Only invent payout in dry-run WITHOUT a live browser/feed
                if payout is None and cfg.get("dry_run", True) and feed is None:
                    payout = 80.0

                decision = risk.allow_trade(
                    payout_percent=payout if payout_filter_on else None,
                    min_payout_percent=min_payout if payout_filter_on else None,
                    martingale_step=mg.step,
                )
                if not decision.allowed:
                    logger.warning("Blocked %s: %s", asset, decision.reason)
                    notify.notify_limit("Quotex", f"{asset}: {decision.reason}")
                    continue

                stake = mg.current_stake()
                expiry = cfg.get("expiry", "1m")
                if executor is None:
                    logger.info("SIGNAL %s %s stake=%s (skip-browser)", asset, sig.side.value, stake)
                    trade_log.log_trade(
                        asset=asset,
                        direction=sig.side.value,
                        expiry=expiry,
                        stake=stake,
                        payout=payout,
                        result="invalid",
                        pnl=0,
                        reason=sig.reason,
                        bar_time=str(sig.bar_time),
                        extra={"mode": "skip_browser"},
                    )
                    notify.notify_entry(
                        "Quotex",
                        asset=asset,
                        direction=sig.side.value,
                        stake=stake,
                        reason=sig.reason,
                        mode="skip_browser",
                    )
                else:
                    order = executor.place(sig.side.value, stake, expiry, payout=payout, asset=asset)
                    notify.notify_entry(
                        "Quotex",
                        asset=asset,
                        direction=sig.side.value,
                        stake=stake,
                        expiry=expiry,
                        payout=payout,
                        dry_run=order.dry_run,
                        reason=sig.reason,
                        entry_price=order.entry_price,
                    )
                    if not order.dry_run and order.ok:
                        order = executor.wait_settlement(expiry, order, asset=asset)
                        if order.result in {"win", "loss"}:
                            risk.record_result(order.pnl)
                            mg.on_result(order.result == "win")
                            notify.notify_exit(
                                "Quotex",
                                asset=asset,
                                result=order.result,
                                pnl=order.pnl,
                                direction=sig.side.value,
                            )
                    trade_log.log_trade(
                        asset=asset,
                        direction=sig.side.value,
                        expiry=expiry,
                        stake=stake,
                        payout=payout,
                        result=order.result or "pending",
                        pnl=order.pnl,
                        reason=sig.reason,
                        bar_time=str(sig.bar_time),
                        entry_price=order.entry_price,
                        extra={"message": order.message, "trade_id": order.trade_id},
                    )

            if once:
                break
            time.sleep(poll)
        return 0
    except Exception as exc:  # noqa: BLE001
        logger.exception("Quotex bot failed")
        write_status("quotex", state="error", error=str(exc))
        try:
            notify.notify_error("Quotex", str(exc))
        except Exception:  # noqa: BLE001
            pass
        return 1
    finally:
        write_status("quotex", state="stopped")
        if session:
            session.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Quotex trading bot")
    parser.add_argument("--once", action="store_true", help="Single scan then exit")
    parser.add_argument("--force-enable", action="store_true", help="Override trading_enabled=false")
    parser.add_argument("--skip-browser", action="store_true", help="No Playwright (signals only)")
    parser.add_argument("--candles-csv", help="Load OHLCV CSV into candle store")
    parser.add_argument("--candles-asset", help="Asset name for --candles-csv")
    parser.add_argument(
        "--live-orders",
        action="store_true",
        help="Disable dry_run for this process (still needs trading_enabled)",
    )
    args = parser.parse_args()
    return run_loop(
        force_enable=args.force_enable,
        once=args.once,
        skip_browser=args.skip_browser,
        candles_csv=args.candles_csv,
        candles_asset=args.candles_asset,
        live_orders=args.live_orders,
    )


if __name__ == "__main__":
    raise SystemExit(main())
