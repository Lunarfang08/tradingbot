"""Agent 5 — Executor: place demo/testnet orders (dry-run safe by default)."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from agents.types import GateDecision, Side

logger = logging.getLogger(__name__)


@dataclass
class ExecutedOrder:
    ok: bool
    idempotency_key: str
    direction: str
    stake: float
    dry_run: bool
    message: str
    expiry_at: str = ""
    entry_price: float | None = None
    raw: dict[str, Any] | None = None


class ExecutorAgent:
    def __init__(
        self,
        platform: str,
        *,
        dry_run: bool = True,
        quotex_executor=None,
        binance_exchange=None,
        platform_cfg: dict | None = None,
    ):
        self.platform = platform
        self.dry_run = dry_run
        self.quotex_executor = quotex_executor
        self.binance_exchange = binance_exchange
        self.platform_cfg = platform_cfg or {}

    def execute(
        self,
        asset: str,
        decision: GateDecision,
        bar_time: Any = None,
        *,
        stake_multiplier: float = 1.0,
    ) -> ExecutedOrder:
        side = decision.side.value
        # Unique per attempt — replay loops reuse bar_time; old keys blocked ledger growth
        key = f"{self.platform}:{asset}:{bar_time}:{side}:{int(time.time() * 1000)}:{uuid.uuid4().hex[:6]}"
        if self.platform == "quotex":
            return self._exec_quotex(asset, side, key, decision, stake_multiplier=stake_multiplier)
        if self.platform == "binance":
            return self._exec_binance(asset, side, key, decision, stake_multiplier=stake_multiplier)
        return ExecutedOrder(False, key, side, 0, self.dry_run, "unknown_platform")

    def _exec_quotex(
        self,
        asset: str,
        side: str,
        key: str,
        decision: GateDecision,
        *,
        stake_multiplier: float = 1.0,
    ) -> ExecutedOrder:
        base = float(self.platform_cfg.get("stake", 2.0))
        stake = round(max(0.01, base * max(0.0, float(stake_multiplier))), 2)
        expiry = str(self.platform_cfg.get("expiry", "1m"))
        minutes = 1
        if expiry.endswith("m"):
            try:
                minutes = int(expiry[:-1])
            except ValueError:
                minutes = 1
        expiry_at = (datetime.now(timezone.utc) + timedelta(minutes=minutes, seconds=5)).isoformat()

        if self.dry_run or self.quotex_executor is None:
            logger.info(
                "DRY-RUN Quotex %s %s stake=%s (x%.2f) conf=%.2f",
                asset,
                side,
                stake,
                stake_multiplier,
                decision.confidence,
            )
            return ExecutedOrder(True, key, side, stake, True, "dry_run", expiry_at=expiry_at)

        # Force dry_run on executor if our flag is set
        prev = getattr(self.quotex_executor, "dry_run", True)
        self.quotex_executor.dry_run = self.dry_run
        try:
            order = self.quotex_executor.place(
                side,
                stake,
                expiry,
                payout=decision.context.get("payout"),
                asset=asset,
            )
            return ExecutedOrder(
                order.ok,
                key,
                side,
                stake,
                order.dry_run,
                order.message,
                expiry_at=expiry_at,
                entry_price=order.entry_price,
                raw={
                    "message": order.message,
                    "trade_id": order.trade_id,
                    "order_id": order.trade_id,
                    "payout": decision.context.get("payout"),
                },
            )
        finally:
            self.quotex_executor.dry_run = prev

    def _exec_binance(
        self,
        symbol: str,
        side: str,
        key: str,
        decision: GateDecision,
        *,
        stake_multiplier: float = 1.0,
    ) -> ExecutedOrder:
        # Spot long-only for BUY; ignore SELL entries in v1 desk
        if side not in {"BUY", "CALL"}:
            return ExecutedOrder(False, key, side, 0, self.dry_run, "spot_long_only_skip")
        risk_pct = float(self.platform_cfg.get("risk_percent", 0.5)) / 100.0 * max(0.0, float(stake_multiplier))
        min_notional = float(self.platform_cfg.get("min_notional_usdt", 12))
        max_notional = float(self.platform_cfg.get("max_notional_usdt", 30))
        exits = self.platform_cfg.get("exits") or {}
        sl_pct = float(exits.get("stop_loss_percent", 1.5)) / 100.0
        tp_pct = float(exits.get("take_profit_percent", 3.0)) / 100.0
        # Hold window for settlement polling (spot is not binary expiry)
        hold_minutes = int(self.platform_cfg.get("hold_minutes", 25))
        expiry_at = (datetime.now(timezone.utc) + timedelta(minutes=hold_minutes)).isoformat()

        if self.dry_run or self.binance_exchange is None:
            stake = max(min_notional, min(max_notional, 20.0 * max(0.0, float(stake_multiplier))))
            logger.info(
                "DRY-RUN Binance BUY %s conf=%.2f stake≈%.2f stake_mult=%.2f",
                symbol,
                decision.confidence,
                stake,
                stake_multiplier,
            )
            return ExecutedOrder(True, key, "BUY", stake, True, "dry_run", expiry_at=expiry_at)

        try:
            bal = self.binance_exchange.fetch_balance()
            free = float(bal.get("USDT", {}).get("free") or 0)
            ticker = self.binance_exchange.fetch_ticker(symbol)
            price = float(ticker.get("last") or 0)
            if price <= 0:
                return ExecutedOrder(False, key, "BUY", 0, False, "bad_price")
            notional = free * risk_pct
            notional = max(min_notional, min(max_notional, notional))
            if notional > free:
                return ExecutedOrder(False, key, "BUY", 0, False, "insufficient_usdt")
            amount = float(self.binance_exchange.amount_to_precision(symbol, notional / price))
            if amount <= 0:
                return ExecutedOrder(False, key, "BUY", 0, False, "zero_size")

            from binance.exits import ExitLevels, place_protective_exits

            order = self.binance_exchange.create_market_buy_order(symbol, amount)
            filled = float(order.get("filled") or amount)
            avg = float(order.get("average") or price)
            stop = avg * (1 - sl_pct)
            take = avg * (1 + tp_pct)
            # Brief settle so free base reflects the fill before exits
            time.sleep(0.4)
            try:
                base = symbol.split("/")[0]
                bal2 = self.binance_exchange.fetch_balance()
                free_base = float(bal2.get(base, {}).get("free") or 0)
                sell_amt = float(
                    self.binance_exchange.amount_to_precision(symbol, min(free_base, filled) * 0.995)
                )
            except Exception:  # noqa: BLE001
                sell_amt = filled
            placed = place_protective_exits(
                self.binance_exchange,
                symbol,
                sell_amt,
                ExitLevels(stop=stop, take=take),
                {"orders": self.platform_cfg.get("orders") or {"exit_type": "oco"}, "exits": exits},
            )
            filled = float(placed.amount or sell_amt or filled)
            if str(placed.mode or "none").lower() in {"", "none"}:
                logger.error(
                    "Binance BUY filled but protective exits failed — refusing to track as healthy entry %s",
                    symbol,
                )
                return ExecutedOrder(
                    False,
                    key,
                    "BUY",
                    float(filled * avg),
                    False,
                    "exits_failed",
                    expiry_at=expiry_at,
                    entry_price=avg,
                    raw={
                        "id": order.get("id"),
                        "tp_id": placed.tp_id,
                        "sl_id": placed.sl_id,
                        "oco_id": placed.oco_id,
                        "exit_mode": placed.mode,
                        "amount": filled,
                        "stop": stop,
                        "take": take,
                        "symbol": symbol,
                    },
                )

            return ExecutedOrder(
                True,
                key,
                "BUY",
                float(filled * avg),
                False,
                "submitted",
                expiry_at=expiry_at,
                entry_price=avg,
                raw={
                    "id": order.get("id"),
                    "tp_id": placed.tp_id,
                    "sl_id": placed.sl_id,
                    "oco_id": placed.oco_id,
                    "exit_mode": placed.mode,
                    "amount": filled,
                    "stop": stop,
                    "take": take,
                    "symbol": symbol,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Binance exec failed")
            return ExecutedOrder(False, key, "BUY", 0, False, str(exc))
