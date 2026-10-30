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
    direction: str | None = None
    entry_price: float | None = None


def _lower_keys(d: dict) -> dict[str, Any]:
    return {str(k).lower(): v for k, v in d.items()}


def _get(d: dict, *names: str) -> Any:
    lower = _lower_keys(d) if any(k != k.lower() for k in d) else d
    # also try original
    for n in names:
        if n in d:
            return d[n]
        if n.lower() in lower:
            return lower[n.lower()]
    return None


def normalize_asset(value: Any) -> str:
    if value is None:
        return "UNKNOWN"
    return str(value).replace("/", "").replace("_", "").replace("-", "").upper().strip()


def extract_asset(d: dict) -> str:
    for k in ("asset", "symbol", "pair", "active", "currency", "name"):
        v = _get(d, k)
        if v:
            return normalize_asset(v)
    return "UNKNOWN"


def looks_like_candle(d: dict) -> bool:
    if not isinstance(d, dict) or len(d) < 3:
        return False
    keys = {str(k).lower() for k in d}
    has_ohlc = {"open", "high", "low", "close"}.issubset(keys) or {"o", "h", "l", "c"}.issubset(keys)
    if not has_ohlc:
        return False
    # Prefer frames that also carry a symbol / time hint
    return True


def looks_like_settlement(d: dict) -> bool:
    if not isinstance(d, dict):
        return False
    keys = {str(k).lower() for k in d}
    has_result = bool(
        keys
        & {
            "profit",
            "pnl",
            "win",
            "won",
            "status",
            "result",
            "income",
            "close_profit",
            "deals",
            "closeReason",
            "close_reason",
        }
    )
    has_id = bool(
        keys
        & {
            "asset",
            "symbol",
            "pair",
            "id",
            "ticket",
            "deal",
            "requestid",
            "option_id",
            "close_ms",
            "openTime",
            "open_time",
        }
    )
    # Deals history rows often look like this
    if has_result and has_id:
        return True
    if "profit" in keys and ("command" in keys or "request_id" in keys or "open_time" in keys):
        return True
    # Quotex-style: command + profit after close
    cmd = str(_get(d, "command") or "").lower()
    if cmd in {"close", "deal", "result", "history"} and ("profit" in keys or "pnl" in keys):
        return True
    return False


def parse_candle_dict(d: dict) -> dict[str, Any] | None:
    if not looks_like_candle(d):
        return None
    try:
        o = float(_get(d, "open", "o"))
        h = float(_get(d, "high", "h"))
        low = float(_get(d, "low", "l"))
        c = float(_get(d, "close", "c"))
    except (TypeError, ValueError):
        return None
    ts = _get(d, "timestamp", "time", "t", "from", "to", "open_time")
    try:
        if ts is None:
            ts_val = datetime.now(timezone.utc)
        elif isinstance(ts, (int, float)):
            n = int(ts)
            # seconds vs ms vs microseconds
            if n > 1e14:
                n = n // 1000
            if n < 1e12:
                n = n * 1000
            ts_val = pd.to_datetime(n, unit="ms", utc=True)
        else:
            ts_val = pd.to_datetime(ts, utc=True, errors="coerce")
            if pd.isna(ts_val):
                ts_val = datetime.now(timezone.utc)
    except Exception:  # noqa: BLE001
        ts_val = datetime.now(timezone.utc)
    vol = _get(d, "volume", "v") or 0
    try:
        vol_f = float(vol)
    except (TypeError, ValueError):
        vol_f = 0.0
    return {
        "timestamp": ts_val,
        "open": o,
        "high": h,
        "low": low,
        "close": c,
        "volume": vol_f,
        "asset": extract_asset(d),
    }


def parse_settlement_dict(d: dict) -> SettlementEvent | None:
    if not looks_like_settlement(d):
        return None
    asset = extract_asset(d)
    trade_id = str(
        _get(d, "id", "ticket", "deal", "requestId", "request_id", "option_id", "close_ms") or ""
    )
    result = "invalid"
    raw_status = str(_get(d, "status", "result", "win", "won") or "").lower()
    win_flag = _get(d, "win", "won")
    if raw_status in {"win", "won", "1", "true", "success", "closed_win"} or win_flag is True:
        result = "win"
    elif raw_status in {"loss", "lost", "0", "false", "fail", "closed_loss"} or win_flag is False:
        result = "loss"
    # percent-style: "profitPercent"
    pnl = 0.0
    for k in ("profit", "pnl", "income", "close_profit", "amount_profit"):
        v = _get(d, k)
        if v is not None:
            try:
                pnl = float(v)
                break
            except (TypeError, ValueError):
                continue
    if result == "invalid" and pnl > 0:
        result = "win"
    elif result == "invalid" and pnl < 0:
        result = "loss"
    direction = _get(d, "direction", "side", "action", "command")
    if direction is not None:
        direction = str(direction).upper()
        if direction in {"1", "CALL", "UP", "BUY"}:
            direction = "CALL"
        elif direction in {"0", "PUT", "DOWN", "SELL"}:
            direction = "PUT"
    entry = _get(d, "open_price", "openPrice", "entry", "price", "strike")
    try:
        entry_f = float(entry) if entry is not None else None
    except (TypeError, ValueError):
        entry_f = None
    return SettlementEvent(
        trade_id=trade_id or f"qx-{asset}-{datetime.now(timezone.utc).timestamp()}",
        asset=asset,
        result=result,
        pnl=pnl,
        raw=d,
        direction=direction if isinstance(direction, str) else None,
        entry_price=entry_f,
    )


def ingest_json_payload(payload: str) -> tuple[list[dict[str, Any]], list[SettlementEvent]]:
    """Parse a raw WS text frame into candle bars and settlements (pure, testable)."""
    candles: list[dict[str, Any]] = []
    settlements: list[SettlementEvent] = []
    if not payload or len(payload) < 5:
        return candles, settlements
    text = payload.strip()
    # socket.io: 42["event", {...}] or bare JSON
    m = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
    if not m:
        return candles, settlements
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return candles, settlements

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        bar = parse_candle_dict(node)
        if bar:
            candles.append(bar)
        evt = parse_settlement_dict(node)
        if evt:
            settlements.append(evt)
        for v in node.values():
            if isinstance(v, (dict, list)):
                walk(v)

    walk(data)
    return candles, settlements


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
        self._ws_frame_count = 0
        self._cdp = None
        self._cdp_bound = False

    def attach(self, *, soft_refresh: bool = False) -> None:
        if self.page is None:
            return
        if not self._attached:
            self.page.on("websocket", self._on_websocket)
            self._attached = True
            logger.info("QuotexFeed WebSocket listener attached")
        self._attach_cdp()
        if soft_refresh:
            self.refresh_sockets()

    def rebind(self, page, *, soft_refresh: bool = True) -> None:
        """After CDP connect / reconnect: re-hook listeners (store preserved)."""
        self.page = page
        self._attached = False
        self._cdp = None
        self._cdp_bound = False
        self.attach(soft_refresh=soft_refresh)

    def refresh_sockets(self) -> None:
        """Reload trade page so sockets reopen under Playwright + CDP listeners."""
        if self.page is None:
            return
        try:
            url = self.page.url or ""
            if "demo-trade" not in url.lower() and "trade" not in url.lower():
                url = "https://quotex.com/en/demo-trade"
            logger.info("QuotexFeed soft-refresh to rebind sockets: %s", url)
            self.page.reload(wait_until="domcontentloaded")
            self.page.wait_for_timeout(1500)
        except Exception as exc:  # noqa: BLE001
            logger.warning("QuotexFeed soft-refresh failed: %s", exc)

    def _attach_cdp(self) -> None:
        """CDP Network.webSocketFrameReceived catches sockets already open at attach time."""
        if self._cdp_bound or self.page is None:
            return
        try:
            self._cdp = self.page.context.new_cdp_session(self.page)
            self._cdp.send("Network.enable")

            def on_frame(params: dict[str, Any]) -> None:
                try:
                    response = (params or {}).get("response") or {}
                    payload = response.get("payloadData")
                    if payload is None:
                        return
                    text = payload if isinstance(payload, str) else str(payload)
                    self._last_ws_at = datetime.now(timezone.utc).isoformat()
                    self._ws_frame_count += 1
                    self._ingest_payload(text)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("cdp ws frame handler: %s", exc)

            self._cdp.on("Network.webSocketFrameReceived", on_frame)
            self._cdp_bound = True
            logger.info("QuotexFeed CDP Network.webSocketFrameReceived bound")
        except Exception as exc:  # noqa: BLE001
            logger.warning("QuotexFeed CDP WS bind failed (DOM fallback still ok): %s", exc)

    def _on_websocket(self, ws) -> None:
        def on_frame(payload: str) -> None:
            self._last_ws_at = datetime.now(timezone.utc).isoformat()
            self._ws_frame_count += 1
            self._ingest_payload(payload)

        try:
            ws.on("framereceived", lambda payload: on_frame(payload if isinstance(payload, str) else str(payload)))
        except Exception as exc:  # noqa: BLE001
            logger.debug("ws framereceived hook failed: %s", exc)

    def health(self) -> dict[str, Any]:
        return {
            "ws_frames": self._ws_frame_count,
            "last_ws_at": self._last_ws_at,
            "cdp_bound": self._cdp_bound,
            "attached": self._attached,
            "settlements_queued": len(self._settlements),
        }

    def _ingest_payload(self, payload: str) -> None:
        candles, settlements = ingest_json_payload(payload)
        for bar in candles:
            self._commit_candle(bar)
        for evt in settlements:
            with self._lock:
                self._settlements.append(evt)

    def ingest_payload(self, payload: str) -> None:
        """Public hook for tests / capture replay."""
        self._ingest_payload(payload)

    def _commit_candle(self, bar: dict[str, Any]) -> None:
        asset = bar.get("asset") or "UNKNOWN"
        if asset == "UNKNOWN":
            return
        row = {k: bar[k] for k in ("timestamp", "open", "high", "low", "close", "volume")}
        with self._lock:
            self._bars.setdefault(asset, []).append(row)
            rows = self._bars[asset][-2000:]
            self._bars[asset] = rows
            df = pd.DataFrame(rows).drop_duplicates(subset=["timestamp"]).sort_values("timestamp")
            df = df.set_index("timestamp")
            try:
                self.store.update(asset, df)
            except Exception as exc:  # noqa: BLE001
                logger.debug("store update failed: %s", exc)

    def pop_settlements(self) -> list[SettlementEvent]:
        with self._lock:
            out = list(self._settlements)
            self._settlements.clear()
            return out

    def poll_dom_fallback(self, asset: str | None = None) -> None:
        """Best-effort scrape of last price / mini OHLC from the trading page when WS is quiet."""
        if self.page is None:
            return
        try:
            price = self._scrape_last_price()
            if price is None:
                logger.debug("DOM candle fallback: no price for %s (WS last=%s)", asset, self._last_ws_at)
                return
            sym = normalize_asset(asset) if asset else "UNKNOWN"
            if sym == "UNKNOWN":
                return
            now = datetime.now(timezone.utc)
            # Bucket into 1-minute bars
            minute = now.replace(second=0, microsecond=0)
            with self._lock:
                rows = self._bars.setdefault(sym, [])
                if rows and pd.Timestamp(rows[-1]["timestamp"]).floor("min") == pd.Timestamp(minute):
                    last = rows[-1]
                    last["high"] = max(float(last["high"]), price)
                    last["low"] = min(float(last["low"]), price)
                    last["close"] = price
                else:
                    rows.append(
                        {
                            "timestamp": minute,
                            "open": price,
                            "high": price,
                            "low": price,
                            "close": price,
                            "volume": 0.0,
                        }
                    )
                kept = rows[-2000:]
                self._bars[sym] = kept
                df = pd.DataFrame(kept).drop_duplicates(subset=["timestamp"]).sort_values("timestamp")
                df = df.set_index("timestamp")
                self.store.update(sym, df)
            logger.debug("DOM fallback updated %s @ %s", sym, price)
        except Exception as exc:  # noqa: BLE001
            logger.debug("DOM candle fallback failed: %s", exc)

    def _scrape_last_price(self) -> float | None:
        assert self.page is not None
        selectors = [
            ".current-price",
            ".chart-price",
            "[class*='currentPrice']",
            "[class*='price-value']",
            ".value__val",
            "text=/^\\d+[.,]\\d+$/",
        ]
        for sel in selectors:
            try:
                loc = self.page.locator(sel)
                if loc.count() == 0:
                    continue
                text = loc.first.inner_text(timeout=800)
                m = re.search(r"(\d+[.,]\d+)", text.replace(" ", ""))
                if m:
                    return float(m.group(1).replace(",", "."))
            except Exception:  # noqa: BLE001
                continue
        # JS fallback: look for chart last close in window state
        try:
            val = self.page.evaluate(
                """() => {
                  const candidates = document.querySelectorAll('[class*="price"], [class*="Price"]');
                  for (const el of candidates) {
                    const t = (el.textContent || '').trim();
                    const m = t.match(/(\\d+[.,]\\d+)/);
                    if (m) return m[1];
                  }
                  return null;
                }"""
            )
            if val:
                return float(str(val).replace(",", "."))
        except Exception:  # noqa: BLE001
            pass
        return None

    def scrape_deals_history(self) -> list[SettlementEvent]:
        """Best-effort parse of closed deals panel for settlement fallback."""
        if self.page is None:
            return []
        events: list[SettlementEvent] = []
        try:
            # Try clicking history / deals tab if present
            for label in ("History", "Deals", "Closed", "Trades"):
                try:
                    tab = self.page.locator(f"text={label}")
                    if tab.count() > 0:
                        tab.first.click(timeout=1500)
                        self.page.wait_for_timeout(400)
                        break
                except Exception:  # noqa: BLE001
                    continue
            rows = self.page.locator(
                ".deals-list__item, .history-item, [class*='deal'], [class*='history-row'], tr"
            )
            n = min(rows.count(), 30)
            for i in range(n):
                try:
                    text = rows.nth(i).inner_text(timeout=500)
                except Exception:  # noqa: BLE001
                    continue
                evt = _parse_deal_row_text(text)
                if evt:
                    events.append(evt)
        except Exception as exc:  # noqa: BLE001
            logger.debug("deals history scrape failed: %s", exc)
        return events

    @property
    def last_ws_at(self) -> str | None:
        return self._last_ws_at

    @property
    def ws_frame_count(self) -> int:
        return self._ws_frame_count


def _parse_deal_row_text(text: str) -> SettlementEvent | None:
    if not text or len(text) < 5:
        return None
    upper = text.upper()
    asset = "UNKNOWN"
    for cand in ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "EUR/USD", "GBP/USD"):
        if cand.replace("/", "") in upper.replace("/", "").replace(" ", ""):
            asset = normalize_asset(cand)
            break
    pnl = 0.0
    m = re.search(r"([+-]?\$?\d+[.,]\d+)", text)
    if m:
        try:
            pnl = float(m.group(1).replace("$", "").replace(",", "."))
        except ValueError:
            pnl = 0.0
    result = "invalid"
    if "WIN" in upper or "PROFIT" in upper or pnl > 0:
        result = "win"
    elif "LOSS" in upper or "LOSE" in upper or pnl < 0:
        result = "loss"
    if result == "invalid":
        return None
    direction = None
    if "CALL" in upper or " UP" in upper or upper.startswith("UP"):
        direction = "CALL"
    elif "PUT" in upper or " DOWN" in upper:
        direction = "PUT"
    return SettlementEvent(
        trade_id=f"dom-{asset}-{hash(text) & 0xFFFFFFFF:x}",
        asset=asset,
        result=result,
        pnl=pnl,
        raw={"text": text[:500]},
        direction=direction,
    )
