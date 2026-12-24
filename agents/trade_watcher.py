"""Agent 6 — TradeWatcher: settle open trades and write results to ledger."""

from __future__ import annotations

import json
import logging
import math
import os
import ccxt
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from binance.commissions import fill_commissions
from shared.ledger import Ledger
from shared.event_log import emit

logger = logging.getLogger(__name__)


def _meta_dry(row: dict[str, Any]) -> bool:
    meta = row.get("meta_json") or "{}"
    try:
        meta_d = json.loads(meta) if isinstance(meta, str) else (meta or {})
    except json.JSONDecodeError:
        return False
    return bool(meta_d.get("dry_run"))


def _norm_asset(value: Any) -> str:
    return str(value or "").replace("/", "").replace("_", "").replace("-", "").upper()


def matches_quotex_trade(row: dict, meta: dict, event) -> bool:
    try:
        pnl = float(event.pnl)
    except (TypeError, ValueError):
        return False
    if (event.result not in {"win", "loss", "flat"} or not event.trade_id or not math.isfinite(pnl)
            or (pnl == 0) != (event.result == "flat")):
        return False
    order_id = str(meta.get("order_id") or "")
    if order_id and not order_id.startswith("local-qx-"):
        return order_id == str(event.trade_id)
    raw = event.raw or {}
    if _norm_asset(event.asset) != _norm_asset(row.get("asset")):
        return False
    if "OTC" in str(raw.get("asset", "")).upper() and "OTC" not in str(row.get("asset", "")).upper():
        return False
    if str(event.direction or "").upper() != str(row.get("direction") or "").upper():
        return False
    try:
        opened = datetime.fromisoformat(str(row["opened_at"]).replace("Z", "+00:00")).timestamp()
        candidate_open = float(raw["openTimestamp"])
        if candidate_open > 1e11:
            candidate_open /= 1000
        stake = float(raw.get("amount", raw.get("stake", 0)))
        expected_stake = float(row["stake"])
        return abs(candidate_open - opened) <= 20 and abs(stake - expected_stake) <= .01
    except (KeyError, TypeError, ValueError):
        return False


class TradeWatcher:
    def __init__(
        self,
        ledger: Ledger,
        platform: str,
        *,
        on_settled: Callable[..., None] | None = None,
        quotex_feed=None,
        binance_exchange=None,
    ):
        self.ledger = ledger
        self.platform = platform
        self.on_settled = on_settled
        self.quotex_feed = quotex_feed
        self.binance_exchange = binance_exchange
        self._next_fee_check = 0.0

    def reconcile_quotex_flats(self, invalid_rows: list[dict[str, Any]]) -> set[str]:
        from quotex.feed import parse_closed_orders_frame

        directory = Path(os.getenv("QUOTEX_ARCHIVE_DIR") or self.ledger.path.parent)
        try:
            with (directory / "quotex_orders.jsonl").open() as journal:
                receipts = {}
                for line in journal:
                    try:
                        raw = json.loads(line)
                        if raw.get("profit") == 0 and raw.get("id"):
                            receipts[str(raw["id"])] = raw
                    except (json.JSONDecodeError, AttributeError):
                        continue
        except OSError:
            return set()
        events = parse_closed_orders_frame(json.dumps(list(receipts.values())), max_age_s=86_400)
        repaired = set()
        for row in invalid_rows:
            opened = datetime.fromisoformat(row["ts"].replace("Z", "+00:00")).timestamp()
            matches = [evt for evt in events if evt.result == "flat"
                       and abs(float(evt.raw["openTimestamp"]) - opened) <= 2
                       and matches_quotex_trade({**row, "opened_at": row["ts"]}, {}, evt)]
            key = row["idempotency_key"]
            if key and len(matches) == 1 and self.ledger.settle_trade_once(key, "quotex", matches[0].trade_id, "flat", 0):
                repaired.add(key)
                logger.info("Reconciled Quotex trade #%s as a confirmed flat settlement", row["id"])
        return repaired

    def register_open(
        self,
        order,
        asset: str,
        decision_reason: str = "",
        *,
        decision_id: int | None = None,
    ) -> None:
        raw = order.raw or {}
        # Dry-run must NOT occupy open_trades — that ghosts already_open on --live-demo.
        if not order.dry_run:
            self.ledger.open_trade(
                idempotency_key=order.idempotency_key,
                platform=self.platform,
                asset=asset,
                direction=order.direction,
                opened_at=datetime.now(timezone.utc).isoformat(),
                expiry_at=order.expiry_at or "",
                stake=order.stake,
                meta={
                    "message": order.message,
                    "dry_run": False,
                    "reason": decision_reason,
                    "decision_id": decision_id,
                    "entry_review": raw.get("entry_review"),
                    "entry_price": order.entry_price,
                    "stop": raw.get("stop"),
                    "take": raw.get("take"),
                    "amount": raw.get("amount"),
                    "entry_commissions": raw.get("entry_commissions"),
                    "tp_id": raw.get("tp_id"),
                    "sl_id": raw.get("sl_id"),
                    "oco_id": raw.get("oco_id"),
                    "exit_mode": raw.get("exit_mode"),
                    "order_id": raw.get("id") or raw.get("order_id") or getattr(order, "trade_id", None),
                },
            )
        emit("entry_recorded", "Position registered", platform=self.platform,
             idempotency_key=order.idempotency_key, asset=asset, direction=order.direction,
             decision_id=decision_id, dry_run=order.dry_run, entry_price=order.entry_price,
             broker_order_id=raw.get("id") or raw.get("order_id"), tp_id=raw.get("tp_id"), sl_id=raw.get("sl_id"))
        self.ledger.record_trade(
            platform=self.platform,
            asset=asset,
            direction=order.direction,
            stake=order.stake,
            entry_price=order.entry_price,
            result="pending" if not order.dry_run else "invalid",
            pnl=0,
            reason=decision_reason,
            idempotency_key=order.idempotency_key,
            decision_id=decision_id,
            extra={"dry_run": order.dry_run, "message": order.message, "entry_review": raw.get("entry_review"),
                   "payout": raw.get("payout")},
            expiry="",
        )

    def _emit_settled(self, pnl: float, result: str) -> None:
        if not self.on_settled:
            return
        try:
            self.on_settled(pnl, result=result)
        except TypeError:
            self.on_settled(pnl)

    def request_price_exit(self, row: dict[str, Any]) -> None:
        meta = json.loads(row.get("meta_json") or "{}")
        if not meta.get("price_rise_exit"):
            meta["price_rise_exit"] = True
            self.ledger.update_open_metadata(row["idempotency_key"], meta)

    def _settle_binance(self, row: dict[str, Any], meta_d: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        """Settle a confirmed protective exit or market sell."""
        key = row["idempotency_key"]
        asset = row.get("asset", "")
        stake = float(row.get("stake") or 0)
        entry = float(meta_d.get("entry_price") or 0)
        stop = float(meta_d.get("stop") or 0)
        take = float(meta_d.get("take") or 0)
        amount = float(meta_d.get("amount") or 0)
        expiry_at = row.get("expiry_at") or ""

        try:
            ticker = self.binance_exchange.fetch_ticker(asset)
            price = float(ticker.get("last") or 0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("binance ticker settle skip: %s", exc)
            return None

        if meta_d.get("exit_client_id") and not meta_d.get("exit_order_id"):
            try:
                previous = self.binance_exchange.fetch_order(None, asset, {"origClientOrderId": meta_d["exit_client_id"]})
                if previous.get("id"):
                    meta_d["exit_order_id"] = str(previous["id"])
                    self.ledger.update_open_metadata(key, meta_d)
                else:
                    return None
            except ccxt.OrderNotFound:
                meta_d.pop("exit_client_id", None)
                self.ledger.update_open_metadata(key, meta_d)
            except Exception:
                return None  # unknown submission outcome: never resubmit blindly

        if not all(math.isfinite(v) and v > 0 for v in (entry, amount)):
            return None
        # Only an exchange-confirmed full fill can settle a position.
        result = None
        exit_price = 0.0
        closed_amount = amount
        tp_id = meta_d.get("tp_id")
        sl_id = meta_d.get("sl_id")
        for oid in (meta_d.get("exit_order_id"), tp_id, sl_id):
            if not oid:
                continue
            try:
                od = self.binance_exchange.fetch_order(str(oid), asset)
                filled = float(od.get("filled") or 0)
                status = str(od.get("status", "")).lower()
                if status in {"closed", "filled", "canceled", "expired"} and filled > 0:
                    fill_price = float(od.get("average") or od.get("price") or 0)
                    if not math.isfinite(fill_price) or fill_price <= 0 or filled > amount * 1.01:
                        return None
                    if filled < amount * 0.99:
                        # Persist terminal partial fills once; continue managing the remainder.
                        meta_d.setdefault("partial_order_ids", []).append(str(oid))
                        meta_d.setdefault("partial_commissions", []).append(fill_commissions(self.binance_exchange, asset, od))
                        meta_d["amount"] = amount - filled
                        meta_d["partial_exit_pnl"] = float(meta_d.get("partial_exit_pnl") or 0) + (fill_price - entry) * filled
                        for field in ("exit_order_id", "tp_id", "sl_id"):
                            if str(meta_d.get(field)) == str(oid):
                                meta_d.pop(field, None)
                        meta_d.pop("exit_client_id", None)
                        self.ledger.update_open_metadata(key, meta_d)
                        return None
                    exit_reason = ("take_profit" if oid == tp_id else "stop_loss" if oid == sl_id else meta_d.get("exit_reason", "market_exit"))
                    exit_price, closed_amount = fill_price, filled
                    result = "win" if exit_price > entry else "loss"
                    break
            except Exception as exc:  # noqa: BLE001
                logger.debug("exit lookup %s: %s", oid, exc)

        if result is None and meta_d.get("exit_order_id"):
            # An accepted sell must be reconciled, never resubmitted on each poll.
            return None
        expired = False
        if expiry_at:
            try:
                expired = now >= datetime.fromisoformat(expiry_at.replace("Z", "+00:00"))
            except ValueError:
                pass
        if result is None and (meta_d.get("price_rise_exit") or (stop and price <= stop) or (take and price >= take) or expired):
            # Cancel only this position's orders, then release its locked base.
            for oid in (tp_id, sl_id):
                if oid:
                    try:
                        self.binance_exchange.cancel_order(str(oid), asset)
                    except Exception as exc:  # noqa: BLE001
                        try:
                            existing = self.binance_exchange.fetch_order(str(oid), asset)
                            if str(existing.get("status", "")).lower() not in {"canceled", "expired", "rejected"}:
                                return None
                        except Exception:
                            return None
            try:
                base = asset.split("/")[0]
                bal = self.binance_exchange.fetch_balance()
                free = float((bal.get(base) or {}).get("free") or 0)
                sell_amt = float(self.binance_exchange.amount_to_precision(asset, min(free, amount)))
                if amount <= 0 or sell_amt < amount * 0.99:
                    # A missing/locked balance is not proof of a completed sale.
                    logger.warning("Binance exit unresolved for %s: available=%s expected=%s", asset, sell_amt, amount)
                    return None
                from agents.executor_agent import client_order_id
                meta_d["exit_client_id"] = client_order_id(key + ":exit")
                self.ledger.update_open_metadata(key, meta_d)
                if meta_d.get("price_rise_exit"):
                    reason = "price_rise"
                elif expired:
                    reason = "timeout"
                else:
                    reason = "stop_loss" if stop and price <= stop else "take_profit"
                meta_d["exit_reason"] = exit_reason = reason
                self.ledger.update_open_metadata(key, meta_d)
                emit("exit_attempt", "Submitting demo sell", platform=self.platform,
                     idempotency_key=key, asset=asset, amount=sell_amt,
                     client_order_id=meta_d["exit_client_id"], reason=reason)
                od = self.binance_exchange.create_market_sell_order(
                    asset, sell_amt, {"newClientOrderId": meta_d["exit_client_id"]})
                emit("exit_receipt", "Sell response received", platform=self.platform,
                     idempotency_key=key, asset=asset, broker_order_id=od.get("id"),
                     status=od.get("status"), filled=od.get("filled"), average=od.get("average"))
                if od.get("id"):
                    meta_d["exit_order_id"] = str(od["id"])
                    self.ledger.update_open_metadata(key, meta_d)
                if str(od.get("status", "")).lower() not in {"closed", "filled"} or float(od.get("filled") or 0) < sell_amt * 0.99:
                    logger.warning("Binance exit not confirmed for %s; keeping position pending", asset)
                    return None
                exit_price = float(od.get("average") or od.get("price") or 0)
                if not math.isfinite(exit_price) or exit_price <= 0:
                    return None
                closed_amount = float(od["filled"])
                result = "win" if exit_price > entry else "loss"
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, ccxt.ExchangeError) and not isinstance(exc, ccxt.NetworkError):
                    meta_d.pop("exit_client_id", None)
                    self.ledger.update_open_metadata(key, meta_d)
                emit("exit_error", "Sell not confirmed; position remains pending", platform=self.platform,
                     idempotency_key=key, asset=asset, error_type=type(exc).__name__,
                     client_order_id=meta_d.get("exit_client_id"))
                logger.warning("Binance exit sell failed for %s; will retry: %s", asset, type(exc).__name__)
                return None

        if result is None:
            return None

        accounting = {}
        if result == "invalid":
            pnl = 0.0
        elif entry > 0 and exit_price > 0 and amount > 0:
            pnl = (exit_price - entry) * closed_amount + float(meta_d.get("partial_exit_pnl") or 0)
            entry_fees = meta_d.get("entry_commissions")
            if entry_fees is None and meta_d.get("order_id"):
                try:
                    buy = self.binance_exchange.fetch_order(meta_d["order_id"], asset)
                    entry_fees = fill_commissions(self.binance_exchange, asset, buy)
                except Exception:
                    pass
            partials = list(meta_d.get("partial_commissions", []))
            if "partial_exit_pnl" in meta_d and not partials:
                partials.append(None)  # Position partially closed by an older release.
            exits = [*partials, fill_commissions(self.binance_exchange, asset, od)]
            accounting = {"gross_pnl": pnl, "exit_reason": exit_reason, "entry_commissions": entry_fees,
                          "entry_order_id": meta_d.get("order_id"), "exit_order_ids": [*meta_d.get("partial_order_ids", []), od.get("id")],
                          "exit_commissions": exits, "fees_complete": entry_fees is not None and None not in exits}
            if accounting["fees_complete"]:
                fees = sum(f["quote_value"] for leg in [entry_fees, *exits] for f in leg)
                pnl -= fees
                accounting.update(fees_usdt=fees, net_pnl=pnl)
            result = "win" if pnl > 0 else "flat" if pnl == 0 else "loss"
        else:
            logger.warning("Binance exit missing fill metadata for %s; keeping pending", asset)
            return None

        self.ledger.update_trade_result(key, result, float(pnl), extra=accounting)
        if result in {"win", "loss"}:
            self._emit_settled(float(pnl), result)
        return {"key": key, "result": result, "pnl": float(pnl)}

    def _retry_missing_fees(self, now):
        # Orders have already closed. Reconcile receipts without repeating settlement callbacks.
        with self.ledger._connect() as db:
            row = db.execute("""SELECT asset, idempotency_key, extra_json FROM trades WHERE platform='binance'
                AND json_extract(extra_json,'$.fees_complete')=0
                AND json_array_length(extra_json,'$.exit_order_ids')=json_array_length(extra_json,'$.exit_commissions')
                AND coalesce(json_extract(extra_json,'$.fee_checked_at'),0) < ?
                ORDER BY coalesce(json_extract(extra_json,'$.fee_checked_at'),0), id LIMIT 1""",
                (now - 900,)).fetchone()
            if not row:
                return
            db.execute("UPDATE trades SET extra_json=json_set(extra_json,'$.fee_checked_at',?) WHERE idempotency_key=?",
                       (now, row["idempotency_key"]))
        meta = json.loads(row["extra_json"])
        def lookup(oid, known):
            if known is not None or not oid:
                return known
            order = self.binance_exchange.fetch_order(oid, row["asset"])
            return fill_commissions(self.binance_exchange, row["asset"], order)
        try:
            entry = lookup(meta.get("entry_order_id"), meta.get("entry_commissions"))
            exits = [lookup(oid, known) for oid, known in zip(meta["exit_order_ids"], meta["exit_commissions"])]
        except Exception as exc:
            logger.debug("Commission lookup for %s: %s", row["asset"], type(exc).__name__)
            return
        if entry is None or None in exits:
            return
        fees = sum(f["quote_value"] for leg in [entry, *exits] for f in leg)
        net = meta["gross_pnl"] - fees
        self.ledger.update_trade_result(row["idempotency_key"], "win" if net > 0 else "flat" if net == 0 else "loss",
            net, extra={"entry_commissions": entry, "exit_commissions": exits, "fees_complete": True,
                        "fees_usdt": fees, "net_pnl": net})

    def poll(self) -> list[dict[str, Any]]:
        settled: list[dict[str, Any]] = []
        opens = self.ledger.list_open_trades(self.platform)
        now = datetime.now(timezone.utc)

        if self.platform == "binance" and self.binance_exchange is not None and not opens and time.monotonic() >= self._next_fee_check:
            self._next_fee_check = time.monotonic() + 60
            self._retry_missing_fees(now.timestamp())

        # Quotex: consume settlement events from feed (index by id + normalized asset)
        feed_by_id: dict[str, Any] = {}
        feed_by_asset: dict[str, list] = {}
        if self.quotex_feed is not None:
            for evt in self.quotex_feed.pop_settlements():
                if evt.trade_id:
                    feed_by_id[str(evt.trade_id)] = evt
                norm = str(evt.asset or "").replace("/", "").replace("_", "").upper()
                feed_by_asset.setdefault(norm, []).append(evt)
            # Also try DOM history when opens are past expiry and WS silent
            try:
                opens_live = [r for r in opens if not _meta_dry(r)]
                if opens_live:
                    for evt in self.quotex_feed.scrape_deals_history():
                        norm = str(evt.asset or "").replace("/", "").replace("_", "").upper()
                        feed_by_asset.setdefault(norm, []).append(evt)
                        if evt.trade_id:
                            feed_by_id[str(evt.trade_id)] = evt
            except Exception as exc:  # noqa: BLE001
                logger.debug("deals history poll: %s", exc)

            for row in self.ledger.uncertain_quotex_orders():
                matches = [e for e in feed_by_id.values() if self._matches_uncertain_quotex(row, e)]
                if len(matches) != 1:
                    continue
                evt = matches[0]
                pnl = float(evt.pnl)
                if self.ledger.reconcile_quotex_uncertainty(row, str(evt.trade_id), float(evt.entry_price), evt.result, pnl):
                    self._emit_settled(pnl, evt.result)
                    settled.append({"key": row["key"], "result": evt.result, "pnl": pnl, "reconciled_uncertain": True})

        for row in opens:
            key = row["idempotency_key"]
            asset = row.get("asset", "")
            expiry_at = row.get("expiry_at") or ""
            meta = row.get("meta_json") or "{}"
            try:
                meta_d = json.loads(meta) if isinstance(meta, str) else (meta or {})
            except json.JSONDecodeError:
                meta_d = {}

            # Dry-run opens: mark invalid after expiry time (no inventing wins)
            if meta_d.get("dry_run"):
                if expiry_at:
                    try:
                        exp = datetime.fromisoformat(expiry_at.replace("Z", "+00:00"))
                        if now >= exp:
                            self.ledger.update_trade_result(key, "invalid", 0.0)
                            settled.append({"key": key, "result": "invalid", "pnl": 0.0})
                    except ValueError:
                        pass
                continue

            evt = None
            if self.platform == "quotex":
                # Prefer broker deal-id binding before fuzzy stake/time matching.
                order_id = str(meta_d.get("order_id") or "")
                if order_id and not order_id.startswith("local-qx-") and order_id in feed_by_id:
                    candidate = feed_by_id[order_id]
                    if matches_quotex_trade(row, meta_d, candidate):
                        evt = candidate
                if evt is None:
                    candidates = {str(e.trade_id): e for entries in feed_by_asset.values() for e in entries}
                    candidates.update(feed_by_id)
                    matches = [e for e in candidates.values() if matches_quotex_trade(row, meta_d, e)]
                    if len(matches) == 1:
                        evt = matches[0]
                    elif len(matches) > 1:
                        logger.warning(
                            "Quotex settle ambiguous for %s: %s candidate receipts — waiting",
                            key,
                            len(matches),
                        )

            if evt is not None and self.platform == "quotex":
                pnl = float(evt.pnl)
                if self.ledger.settle_trade_once(key, self.platform, str(evt.trade_id), evt.result, pnl):
                    self._emit_settled(pnl, str(evt.result))
                    settled.append({"key": key, "result": evt.result, "pnl": pnl})
                continue

            if self.platform == "binance" and self.binance_exchange is not None:
                binance_settle = self._settle_binance(row, meta_d, now)
                if binance_settle is not None:
                    settled.append(binance_settle)
                continue

            # Quotex: keep pending until history scrape + expiry grace complete
            if expiry_at and self.platform == "quotex":
                try:
                    from datetime import timedelta

                    exp = datetime.fromisoformat(expiry_at.replace("Z", "+00:00"))
                    # Allow ~90s after expiry for history panel / WS settle before invalid
                    if now < exp + timedelta(seconds=90):
                        continue
                    # One more scrape before invalidating — prefer reconcile over halt.
                    try:
                        if self.quotex_feed is not None:
                            for late in self.quotex_feed.scrape_deals_history():
                                if late.trade_id:
                                    feed_by_id[str(late.trade_id)] = late
                            order_id = str(meta_d.get("order_id") or "")
                            late_evt = None
                            if order_id and order_id in feed_by_id and matches_quotex_trade(row, meta_d, feed_by_id[order_id]):
                                late_evt = feed_by_id[order_id]
                            else:
                                late_matches = [e for e in feed_by_id.values() if matches_quotex_trade(row, meta_d, e)]
                                if len(late_matches) == 1:
                                    late_evt = late_matches[0]
                            if late_evt is not None:
                                pnl = float(late_evt.pnl)
                                if self.ledger.settle_trade_once(
                                    key, self.platform, str(late_evt.trade_id), late_evt.result, pnl
                                ):
                                    self._emit_settled(pnl, str(late_evt.result))
                                    settled.append({"key": key, "result": late_evt.result, "pnl": pnl})
                                    continue
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("late settle scrape: %s", exc)
                    logger.error(
                        "ALERT Quotex settle unmatched after grace — marking invalid key=%s asset=%s "
                        "(will halt new entries until reconciled)",
                        key,
                        asset,
                    )
                    # Unmatched history cannot prove the outcome of this trade.
                    self.ledger.update_trade_result(key, "invalid", 0.0)
                    self._emit_settled(0.0, "invalid")
                    settled.append({"key": key, "result": "invalid", "pnl": 0.0})
                except ValueError:
                    pass
                continue

            # Other platforms (e.g., Exness): reconcile EA acks, flat heartbeat, and expiry timeout.
            if self.platform == "exness":
                try:
                    from exness.agent_io import read_acks, read_ea_status

                    acks = read_acks()
                    ack = acks.get(key)
                    if ack:
                        ack_res = str(ack.get("result") or "").lower()
                        if ack_res.startswith("rejected") or ack_res.startswith("ignored"):
                            self.ledger.update_trade_result(
                                key,
                                "invalid",
                                0.0,
                                extra={"closed_via": "ea_ack_rejected", "ack_result": ack_res},
                            )
                            settled.append({"key": key, "result": "invalid", "pnl": 0.0})
                            continue
                    opened_raw = row.get("opened_at") or ""
                    age_s = 0.0
                    if opened_raw:
                        opened_dt = datetime.fromisoformat(str(opened_raw).replace("Z", "+00:00"))
                        if opened_dt.tzinfo is None:
                            opened_dt = opened_dt.replace(tzinfo=timezone.utc)
                        age_s = (now - opened_dt).total_seconds()
                    ea_status = read_ea_status() or {}
                    ea_total = ea_status.get("total_open_count")
                    ea_open = ea_status.get("open_count")
                    ea_sym = _norm_asset(ea_status.get("symbol") or "").rstrip("M")
                    row_sym = _norm_asset(asset).rstrip("M")
                    ea_flat = (
                        (ea_total is not None and int(ea_total) == 0)
                        or (ea_open is not None and int(ea_open) == 0 and ea_sym and ea_sym == row_sym)
                    )
                    if ea_flat and age_s >= 90:
                        self.ledger.update_trade_result(
                            key,
                            "invalid",
                            0.0,
                            extra={"closed_via": "ea_flat_reconcile", "age_s": round(age_s, 1)},
                        )
                        settled.append({"key": key, "result": "invalid", "pnl": 0.0})
                        continue
                    if not expiry_at and age_s >= 1800:
                        self.ledger.update_trade_result(
                            key,
                            "invalid",
                            0.0,
                            extra={"closed_via": "exness_stale_expiry", "age_s": round(age_s, 1)},
                        )
                        settled.append({"key": key, "result": "invalid", "pnl": 0.0})
                        continue
                except Exception as exc:  # noqa: BLE001
                    logger.debug("exness reconcile skip: %s", exc)
            if expiry_at:
                try:
                    from datetime import timedelta

                    exp = datetime.fromisoformat(expiry_at.replace("Z", "+00:00"))
                    if now >= exp + timedelta(seconds=30):
                        self.ledger.update_trade_result(key, "invalid", 0.0)
                        settled.append({"key": key, "result": "invalid", "pnl": 0.0})
                except ValueError:
                    pass
        if settled:
            try:
                self.ledger.export_csv(self.platform)
            except Exception as exc:  # noqa: BLE001
                logger.debug("csv export: %s", exc)
        return settled

    @staticmethod
    def _matches_uncertain_quotex(row, event):
        if not matches_quotex_trade(row, {}, event):
            return False
        try:
            expected = datetime.fromisoformat(row["opened_at"]).timestamp()
            opened = float(event.raw["openTimestamp"])
            closed = float(event.raw["closeTimestamp"])
            expiry = int(row["expiry"].removesuffix("m")) * 60
            return (event.raw["isDemo"] == 1 and expected - 1 <= opened <= expected + 8
                    and abs(closed - opened - expiry) <= 2
                    and math.isfinite(float(event.entry_price)) and float(event.entry_price) > 0)
        except (KeyError, TypeError, ValueError):
            return False
