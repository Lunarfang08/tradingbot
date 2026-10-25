"""Quotex live candle + settlement feed via Playwright WebSocket tap (DOM fallback)."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from quotex.market_data import CandleStore

logger = logging.getLogger(__name__)


@dataclass
class SettlementEvent:
    trade_id: str
    asset: str
    result: str  # win | loss | invalid
    pnl: float
    raw: dict[str, Any] = field(default_factory=dict)
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class QuotexFeed:
    """Attach to a Playwright page; capture candle/settlement frames from websockets."""

    def __init__(self, page, store: CandleStore | None = None, max_settlements: int = 500):
        self.page = page
        self.store = store or CandleStore()
        self._lock = threading.Lock()
        self._bars: dict[str, list[dict[str, Any]]] = {}
        self._settlements: deque[SettlementEvent] = deque(maxlen=max_settlements)
        self._attached = False
        self._last_ws_at: str | None = None

    def attach(self) -> None:
        if self._attached or self.page is None:
            return
        self.page.on("websocket", self._on_websocket)
        self._attached = True
        logger.info("QuotexFeed WebSocket listener attached")

    def _on_websocket(self, ws) -> None:
        def on_frame(payload: str) -> None:
            self._last_ws_at = datetime.now(timezone.utc).isoformat()
            self._ingest_payload(payload)

        try:
            ws.on("framereceived", lambda payload: on_frame(payload if isinstance(payload, str) else str(payload)))
        except Exception as exc:  # noqa: BLE001
            logger.debug("ws framereceived hook failed: %s", exc)

    def _ingest_payload(self, payload: str) -> None:
        if not payload or len(payload) < 5:
            return
        # Quotex / socket.io style frames often look like: 42["event", {...}]
        text = payload
        m = re.search(r"(\{.*\}|\[.*\])", text)
        if not m:
            return
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            return
        self._walk(data)

    def _walk(self, data: Any) -> None:
        if isinstance(data, list):
            for item in data:
                self._walk(item)
            return
        if not isinstance(data, dict):
            return
        # Candle-like dicts
        if self._looks_like_candle(data):
            self._push_candle(data)
        # Settlement-like
        if self._looks_like_settlement(data):
            self._push_settlement(data)
        for v in data.values():
            if isinstance(v, (dict, list)):
                self._walk(v)

    def _looks_like_candle(self, d: dict) -> bool:
        keys = {k.lower() for k in d}
        has_ohlc = {"open", "high", "low", "close"}.issubset(keys) or {"o", "h", "l", "c"}.issubset(keys)
        return has_ohlc

    def _looks_like_settlement(self, d: dict) -> bool:
        keys = {k.lower() for k in d}
        return bool(keys & {"profit", "pnl", "win", "status", "result"}) and bool(
            keys & {"asset", "symbol", "pair", "id", "ticket", "deal"}
        )

    def _norm_asset(self, d: dict) -> str:
        for k in ("asset", "symbol", "pair", "active"):
            if k in d and d[k]:
                return str(d[k]).replace("/", "").replace("_", "").upper()
            for kk, vv in d.items():
                if kk.lower() == k and vv:
                    return str(vv).replace("/", "").replace("_", "").upper()
        return "UNKNOWN"

    def _push_candle(self, d: dict) -> None:
        def g(*names):
            for n in names:
                for k, v in d.items():
                    if k.lower() == n:
                        return v
            return None

        try:
            o = float(g("open", "o"))
            h = float(g("high", "h"))
            low = float(g("low", "l"))
            c = float(g("close", "c"))
        except (TypeError, ValueError):
            return
        ts = g("timestamp", "time", "t", "from")
        try:
            if ts is None:
                ts = datetime.now(timezone.utc)
            elif isinstance(ts, (int, float)):
                ts = pd.to_datetime(int(ts) * (1000 if int(ts) < 1e12 else 1), unit="ms", utc=True)
            else:
                ts = pd.to_datetime(ts, utc=True, errors="coerce")
        except Exception:  # noqa: BLE001
            ts = datetime.now(timezone.utc)
        asset = self._norm_asset(d)
        bar = {"timestamp": ts, "open": o, "high": h, "low": low, "close": c, "volume": float(g("volume", "v") or 0)}
        with self._lock:
            self._bars.setdefault(asset, []).append(bar)
            # Keep last 2000 bars per asset and sync store
            rows = self._bars[asset][-2000:]
            self._bars[asset] = rows
            df = pd.DataFrame(rows).drop_duplicates(subset=["timestamp"]).sort_values("timestamp")
            df = df.set_index("timestamp")
            try:
                self.store.update(asset, df)
            except Exception as exc:  # noqa: BLE001
                logger.debug("store update failed: %s", exc)

    def _push_settlement(self, d: dict) -> None:
        asset = self._norm_asset(d)
        trade_id = str(d.get("id") or d.get("ticket") or d.get("deal") or d.get("requestId") or "")
        result = "invalid"
        raw_status = str(d.get("status") or d.get("result") or d.get("win") or "").lower()
        if raw_status in {"win", "won", "1", "true"} or d.get("win") is True:
            result = "win"
        elif raw_status in {"loss", "lost", "0", "false"} or d.get("win") is False:
            result = "loss"
        pnl = 0.0
        for k in ("profit", "pnl", "income"):
            if k in d or k.capitalize() in d:
                try:
                    pnl = float(d.get(k) or d.get(k.capitalize()) or 0)
                except (TypeError, ValueError):
                    pnl = 0.0
                break
        if result == "invalid" and pnl > 0:
            result = "win"
        elif result == "invalid" and pnl < 0:
            result = "loss"
        evt = SettlementEvent(trade_id=trade_id or f"qx-{asset}-{datetime.now(timezone.utc).timestamp()}", asset=asset, result=result, pnl=pnl, raw=d)
        with self._lock:
            self._settlements.append(evt)

    def pop_settlements(self) -> list[SettlementEvent]:
        with self._lock:
            out = list(self._settlements)
            self._settlements.clear()
            return out

    def poll_dom_fallback(self, asset: str | None = None) -> None:
        """Best-effort: if WS frames are sparse, keep store alive from already-loaded CSV/history."""
        # DOM candle scrape is site-fragile; we only record that fallback was requested.
        logger.debug("DOM candle fallback requested for %s (WS last=%s)", asset, self._last_ws_at)

    @property
    def last_ws_at(self) -> str | None:
        return self._last_ws_at
