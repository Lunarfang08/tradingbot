"""Agent 5 — Executor: place demo/testnet orders (dry-run safe by default)."""

from __future__ import annotations

import logging
import hashlib
import math

import ccxt
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from agents.types import GateDecision, Side

logger = logging.getLogger(__name__)


def entry_key(platform: str, asset: str, bar_time) -> str:
    return f"{platform}:{asset}:{bar_time}"


def client_order_id(key: str) -> str:
    return "desk" + hashlib.sha256(key.encode()).hexdigest()[:28]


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
        key = (f"dry:{uuid.uuid4().hex}" if self.dry_run else entry_key(self.platform, asset, bar_time))
        if (not decision.approved or side not in {"CALL", "PUT", "BUY", "SELL"}
                or not math.isfinite(decision.confidence) or not 0 <= decision.confidence <= 1
                or not math.isfinite(stake_multiplier) or stake_multiplier <= 0):
            return ExecutedOrder(False, key, side, 0, self.dry_run, "decision_not_executable")
        if not self.dry_run and bar_time is None:
            return ExecutedOrder(False, key, side, 0, False, "missing_bar_time")
        if self.platform == "quotex":
            return self._exec_quotex(asset, side, key, decision, stake_multiplier=stake_multiplier)
        if self.platform == "binance":
            return self._exec_binance(asset, side, key, decision, stake_multiplier=stake_multiplier)
        if self.platform == "exness":
            return self._exec_exness(asset, side, key, decision, stake_multiplier=stake_multiplier)
        return ExecutedOrder(False, key, side, 0, self.dry_run, "unknown_platform")

    def _exec_exness(
        self,
        asset: str,
        side: str,
        key: str,
        decision: GateDecision,
        *,
        stake_multiplier: float = 1.0,
    ) -> ExecutedOrder:
        """Approve an MT5 entry — EA places the order after reading the command file."""
        from exness.agent_io import write_entry_command

        move = decision.context.get("move_bps") if decision.context else None
        hold_minutes = int(self.platform_cfg.get("hold_minutes") or 30)
        expiry_at = (datetime.now(timezone.utc) + timedelta(minutes=hold_minutes)).isoformat()
        if self.dry_run:
            logger.info(
                "DRY-RUN Exness %s %s conf=%.2f move=%s",
                asset,
                side,
                decision.confidence,
                move,
            )
            return ExecutedOrder(
                True,
                key,
                side,
                float(self.platform_cfg.get("max_lot") or 0.1),
                True,
                "dry_run",
                expiry_at=expiry_at,
                entry_price=float((decision.context or {}).get("price") or 0) or None,
                raw={"mode": "agent_command", "dry_run": True},
            )
        written = write_entry_command(
            side=side,
            symbol=asset,
            command_id=key,
            confidence=float(decision.confidence or 0),
            move_bps=float(move) if move is not None else None,
            reason=str(decision.reason or "agent"),
        )
        if not written:
            return ExecutedOrder(False, key, side, 0, False, "exness_command_write_failed")
        logger.info("Exness agent approved %s %s -> EA command (%s file(s))", asset, side, len(written))
        return ExecutedOrder(
            True,
            key,
            side,
            float(self.platform_cfg.get("max_lot") or 0.1),
            False,
            "agent_command_submitted",
            expiry_at=expiry_at,
            entry_price=float((decision.context or {}).get("price") or 0) or None,
            raw={"mode": "agent_command", "files": written, "command_id": key},
        )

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

        if not self.dry_run and self.quotex_executor is None:
            return ExecutedOrder(False, key, side, 0, False, "quotex_executor_missing")
        if self.dry_run:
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
                    "payout": order.payout,
                    "click_started_at": order.click_started_at,
                    "expiry": order.expiry,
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

        if not self.dry_run and self.binance_exchange is None:
            return ExecutedOrder(False, key, side, 0, False, "binance_exchange_missing")
        if self.dry_run:
            stake = max(min_notional, min(max_notional, 20.0 * max(0.0, float(stake_multiplier))))
            logger.info(
                "DRY-RUN Binance BUY %s conf=%.2f stake≈%.2f stake_mult=%.2f",
                symbol,
                decision.confidence,
                stake,
                stake_multiplier,
            )
            return ExecutedOrder(True, key, "BUY", stake, True, "dry_run", expiry_at=expiry_at)

        from shared.safety import assert_demo_exchange
        from binance.exits import ExitLevels, PlacedExits, place_protective_exits

        assert_demo_exchange(self.binance_exchange)
        try:
            bal = self.binance_exchange.fetch_balance()
            free = float(bal.get("USDT", {}).get("free") or 0)
            price = float(self.binance_exchange.fetch_ticker(symbol).get("last") or 0)
            if not math.isfinite(price) or price <= 0:
                return ExecutedOrder(False, key, side, 0, False, "bad_price")
            notional = max(min_notional, min(max_notional, free * risk_pct))
            if notional > free:
                return ExecutedOrder(False, key, side, 0, False, "insufficient_usdt")
            amount = float(self.binance_exchange.amount_to_precision(symbol, notional / price))
            if not math.isfinite(amount) or amount <= 0:
                return ExecutedOrder(False, key, side, 0, False, "zero_size")
            if (minimum := decision.context.get("min_entry_notional")) is not None and amount * price < minimum:
                return ExecutedOrder(False, key, side, 0, False, "below_cost_min_notional")
            if not (0 < sl_pct < 1 and tp_pct > 0):
                return ExecutedOrder(False, key, side, 0, False, "invalid_exit_levels")
        except Exception as exc:
            logger.warning("Binance entry preflight failed: %s", type(exc).__name__)
            return ExecutedOrder(False, key, side, 0, False, "entry_preflight_failed")

        params = {"newClientOrderId": client_order_id(key)}
        try:
            order = self.binance_exchange.create_market_buy_order(symbol, amount, params)
        except ccxt.NetworkError:
            # A timeout is not a rejection: look up the same client id, never submit again.
            try:
                order = self.binance_exchange.fetch_order(None, symbol, {"origClientOrderId": client_order_id(key)})
            except Exception:
                return ExecutedOrder(False, key, side, 0, False, "submission_uncertain")
        except ccxt.ExchangeError as exc:
            logger.warning("Binance entry rejected: %s", type(exc).__name__)
            return ExecutedOrder(False, key, side, 0, False, "entry_rejected")
        except Exception:
            return ExecutedOrder(False, key, side, 0, False, "submission_uncertain")

        try:
            if str(order.get("status", "")).lower() not in {"closed", "filled"}:
                order = self.binance_exchange.fetch_order(str(order["id"]), symbol)
            filled = float(order.get("filled") or 0)
            avg = float(order.get("average") or 0)
            if (str(order.get("status", "")).lower() not in {"closed", "filled", "canceled"}
                    or not math.isfinite(filled) or not math.isfinite(avg) or filled <= 0 or avg <= 0):
                return ExecutedOrder(False, key, side, 0, False, "submission_uncertain")
        except Exception:
            return ExecutedOrder(False, key, side, 0, False, "submission_uncertain")

        stop, take = avg * (1 - sl_pct), avg * (1 + tp_pct)
        try:
            placed = place_protective_exits(
                self.binance_exchange, symbol, filled, ExitLevels(stop=stop, take=take),
                {"orders": self.platform_cfg.get("orders") or {"exit_type": "oco"}, "exits": exits},
            )
        except Exception as exc:
            logger.error("Protective exits failed after confirmed BUY: %s", type(exc).__name__)
            placed = PlacedExits(amount=filled)
        from binance.commissions import fill_commissions
        commissions = fill_commissions(self.binance_exchange, symbol, order)
        protected = float(placed.amount or filled)
        ok = str(placed.mode or "none").lower() not in {"", "none"} and bool(placed.sl_id or placed.tp_id)
        return ExecutedOrder(
            ok, key, "BUY", filled * avg, False, "submitted" if ok else "exits_failed",
            expiry_at=expiry_at, entry_price=avg,
            raw={"id": order.get("id"), "entry_commissions": commissions, "tp_id": placed.tp_id, "sl_id": placed.sl_id,
                 "oco_id": placed.oco_id, "exit_mode": placed.mode, "amount": protected,
                 "stop": stop, "take": take, "symbol": symbol},
        )
