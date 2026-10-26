"""Agent 6 — TradeWatcher: settle open trades and write results to ledger."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

from shared.ledger import Ledger

logger = logging.getLogger(__name__)


def _meta_dry(row: dict[str, Any]) -> bool:
    import json

    meta = row.get("meta_json") or "{}"
    try:
        meta_d = json.loads(meta) if isinstance(meta, str) else (meta or {})
    except json.JSONDecodeError:
        return False
    return bool(meta_d.get("dry_run"))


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

    def register_open(
        self,
        order,
        asset: str,
        decision_reason: str = "",
        *,
        decision_id: int | None = None,
    ) -> None:
        raw = order.raw or {}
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
                "dry_run": order.dry_run,
                "reason": decision_reason,
                "decision_id": decision_id,
                "entry_price": order.entry_price,
                "stop": raw.get("stop"),
                "take": raw.get("take"),
                "amount": raw.get("amount"),
                "tp_id": raw.get("tp_id"),
                "order_id": raw.get("id"),
            },
        )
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
            extra={"dry_run": order.dry_run, "message": order.message},
            expiry="",
        )

    def _emit_settled(self, pnl: float, result: str) -> None:
        if not self.on_settled:
            return
        try:
            self.on_settled(pnl, result=result)
        except TypeError:
            self.on_settled(pnl)

    def _settle_binance(self, row: dict[str, Any], meta_d: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        """Mark win/loss from TP fill, stop hit, or hold timeout (market flatten)."""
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

        # TP already filled? base free ≈ 0 and price near/above take
        base = asset.split("/")[0] if "/" in asset else asset
        try:
            bal = self.binance_exchange.fetch_balance()
            free_base = float(bal.get(base, {}).get("free") or 0)
        except Exception:  # noqa: BLE001
            free_base = amount

        result = None
        exit_price = price

        # Prefer actual TP / SL exchange orders when ids are known.
        tp_id = meta_d.get("tp_id")
        sl_id = meta_d.get("sl_id")
        if tp_id:
            try:
                od = self.binance_exchange.fetch_order(str(tp_id), asset)
                status = str(od.get("status") or "").lower()
                filled = float(od.get("filled") or 0)
                if status in {"closed", "filled"} and filled > 0:
                    exit_price = float(od.get("average") or od.get("price") or price)
                    result = "win" if (entry <= 0 or exit_price >= entry) else "loss"
            except Exception as exc:  # noqa: BLE001
                logger.debug("tp order lookup %s: %s", tp_id, exc)
        if result is None and sl_id:
            try:
                od = self.binance_exchange.fetch_order(str(sl_id), asset)
                status = str(od.get("status") or "").lower()
                filled = float(od.get("filled") or 0)
                if status in {"closed", "filled"} and filled > 0:
                    exit_price = float(od.get("average") or od.get("price") or price)
                    result = "loss"
            except Exception as exc:  # noqa: BLE001
                logger.debug("sl order lookup %s: %s", sl_id, exc)

        if result is None and take and free_base <= max(amount * 0.05, 1e-12) and price >= take * 0.998:
            result = "win"
            exit_price = take
        elif stop and price <= stop:
            result = "loss"
            exit_price = stop
            if free_base > 0 and amount > 0:
                try:
                    sell_amt = min(free_base, amount)
                    sell_amt = float(self.binance_exchange.amount_to_precision(asset, sell_amt))
                    if sell_amt > 0:
                        self.binance_exchange.create_market_sell_order(asset, sell_amt)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Binance SL sell failed: %s", exc)
        elif take and price >= take:
            result = "win"
            exit_price = take
            if free_base > 0 and amount > 0:
                try:
                    sell_amt = min(free_base, amount)
                    sell_amt = float(self.binance_exchange.amount_to_precision(asset, sell_amt))
                    if sell_amt > 0:
                        self.binance_exchange.create_market_sell_order(asset, sell_amt)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Binance TP market sell failed: %s", exc)
        elif expiry_at:
            try:
                from datetime import timedelta

                exp = datetime.fromisoformat(expiry_at.replace("Z", "+00:00"))
                if now >= exp:
                    # Unlock coins sitting in an unfilled limit sell, then flatten.
                    if tp_id:
                        try:
                            self.binance_exchange.cancel_order(str(tp_id), asset)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("cancel tp before flatten: %s", exc)
                    try:
                        bal = self.binance_exchange.fetch_balance()
                        free_base = float(bal.get(base, {}).get("free") or 0)
                    except Exception:  # noqa: BLE001
                        pass
                    if free_base > 0 and amount > 0:
                        try:
                            sell_amt = min(free_base, amount)
                            sell_amt = float(self.binance_exchange.amount_to_precision(asset, sell_amt))
                            if sell_amt > 0:
                                self.binance_exchange.create_market_sell_order(asset, sell_amt)
                                ticker = self.binance_exchange.fetch_ticker(asset)
                                exit_price = float(ticker.get("last") or price)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("Binance timeout flatten failed: %s", exc)
                    if entry > 0 and exit_price > 0:
                        result = "win" if exit_price >= entry else "loss"
                    else:
                        result = "invalid"
            except ValueError:
                return None

        if result is None:
            return None

        if result == "invalid":
            pnl = 0.0
        elif entry > 0 and exit_price > 0 and amount > 0:
            pnl = (exit_price - entry) * amount
        else:
            pnl = stake * 0.03 if result == "win" else -stake * 0.015

        self.ledger.update_trade_result(key, result, float(pnl))
        if result in {"win", "loss"}:
            self._emit_settled(float(pnl), result)
        return {"key": key, "result": result, "pnl": float(pnl)}

    def poll(self) -> list[dict[str, Any]]:
        settled: list[dict[str, Any]] = []
        opens = self.ledger.list_open_trades(self.platform)
        now = datetime.now(timezone.utc)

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

        for row in opens:
            key = row["idempotency_key"]
            asset = row.get("asset", "")
            expiry_at = row.get("expiry_at") or ""
            meta = row.get("meta_json") or "{}"
            import json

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

            # Live Quotex: match by trade_id first, then asset + time window
            evt = None
            order_id = str(meta_d.get("order_id") or meta_d.get("trade_id") or "")
            if order_id and order_id in feed_by_id:
                evt = feed_by_id[order_id]
            else:
                norm_asset = str(asset).replace("/", "").replace("_", "").upper()
                candidates = feed_by_asset.get(norm_asset) or feed_by_asset.get(asset) or []
                # Prefer newest unused settlement for this asset
                for cand in reversed(candidates):
                    if cand.result in {"win", "loss"}:
                        evt = cand
                        break

            if evt is not None and self.platform == "quotex":
                pnl = float(evt.pnl)
                if pnl == 0 and evt.result in {"win", "loss"}:
                    stake = float(row.get("stake") or 0)
                    payout = float(meta_d.get("payout") or 80) / 100.0
                    pnl = stake * payout if evt.result == "win" else -stake
                self.ledger.update_trade_result(key, evt.result, pnl)
                self._emit_settled(pnl, str(evt.result))
                settled.append({"key": key, "result": evt.result, "pnl": pnl})
                # consume so another open doesn't reuse same event
                if evt.trade_id in feed_by_id:
                    del feed_by_id[evt.trade_id]
                norm = str(evt.asset or "").replace("/", "").replace("_", "").upper()
                if norm in feed_by_asset:
                    feed_by_asset[norm] = [e for e in feed_by_asset[norm] if e is not evt]
                continue

            # Binance Spot demo: settle via TP fill / SL / hold timeout
            if self.platform == "binance" and self.binance_exchange is not None:
                binance_settle = self._settle_binance(row, meta_d, now)
                if binance_settle is not None:
                    settled.append(binance_settle)
                continue

            # Expiry timeout without settlement → invalid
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
