"""Quotex live candle + settlement feed via Playwright WebSocket tap (DOM fallback)."""

from __future__ import annotations

import json
import logging
import math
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
    result: str  # win | loss | flat | invalid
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
    value = str(value).strip().upper()
    otc = re.search(r"(?:[_ -]OTC|\(OTC\))$", value)
    pair = value[:otc.start()] if otc else value
    return re.sub(r"[/_\s-]", "", pair) + ("_OTC" if otc else "")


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
    direction = _get(d, "direction", "side", "action")
    command = _get(d, "command")
    if direction is None and command is not None:
        direction = {"0": "CALL", "1": "PUT"}.get(str(command), command)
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


def parse_history_frame(data: Any, now: datetime | None = None) -> tuple[str, list[dict[str, Any]]] | None:
    """Parse Quotex's chart-history frame (socket.io binary attachment) into closed 1m bars.

    Frame body: {"asset": "EURUSD", "period": 60, "history": [[ts, price, ..]], "candles":
    [[open_ts, open, close, high, low, ticks, last_tick_ts], ... newest first]}.
    The still-forming candle is dropped so the live feed owns it.
    """
    if isinstance(data, (bytes, bytearray)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(data, str):
        text = data
    else:
        return None
    text = text.lstrip("\x04").strip()
    if not text.startswith("{") or '"candles"' not in text or '"asset"' not in text:
        return None
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        return None
    rows = d.get("candles")
    if not isinstance(rows, list) or not d.get("asset"):
        return None
    period = int(d.get("period") or 60)
    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    raw_asset = str(d["asset"])
    asset = normalize_asset(raw_asset)
    bars: list[dict[str, Any]] = []
    for r in rows:
        try:
            ts, o, c, h, low = (float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            vol = float(r[5]) if len(r) > 5 else 0.0
        except (TypeError, ValueError, IndexError):
            continue
        if ts + period > now_ts:  # forming candle
            continue
        bars.append(
            {
                "timestamp": pd.to_datetime(int(ts), unit="s", utc=True),
                "open": o,
                "high": h,
                "low": low,
                "close": c,
                "volume": vol,
            }
        )
    bars.sort(key=lambda b: b["timestamp"])
    return (asset, bars) if bars else None


def parse_tick_frame(data: Any) -> list[tuple[str, float, float]]:
    """Parse live price ticks: binary frame body like [["EURUSD", 1794997752.263, 1.0973, 1]]."""
    if isinstance(data, (bytes, bytearray)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            return []
    elif isinstance(data, str):
        text = data
    else:
        return []
    text = text.lstrip("\x04").strip()
    if not text.startswith("[[") or len(text) > 4000:
        return []
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        return []
    out: list[tuple[str, float, float]] = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 3 or not isinstance(r[0], str):
            continue
        try:
            ts, price = float(r[1]), float(r[2])
        except (TypeError, ValueError):
            continue
        if ts < 1e9 or price <= 0:
            continue
        out.append((normalize_asset(r[0]), ts, price))
    return out


def parse_closed_orders_frame(
    data: Any, now: datetime | None = None, max_age_s: float = 1800.0
) -> list[SettlementEvent]:
    """Parse Quotex closed-order frames ([{id, amount, profit, command, asset, closeTimestamp,...}]).

    Only DEMO orders closed within max_age_s are returned, so old history sent on page load can
    never settle a fresh trade. command 0 = CALL, 1 = PUT. profit>0 win, profit<0 loss, refund skipped.
    """
    if isinstance(data, (bytes, bytearray)):
        try:
            text = bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            return []
    elif isinstance(data, str):
        text = data
    else:
        return []
    text = text.lstrip("\x04").strip()
    if not text.startswith("[{") or '"closeTimestamp"' not in text or '"profit"' not in text:
        return []
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        return []
    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    out: list[SettlementEvent] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            closed = float(r["closeTimestamp"])
            profit = float(r["profit"])
        except (KeyError, TypeError, ValueError):
            continue
        if r.get("isDemo") != 1 or now_ts - closed > max_age_s or closed > now_ts + 3:  # not yet closed = just-opened order
            continue
        if r.get("refundTimestamp"):
            continue  # tie/refund: not a win or a loss
        if not math.isfinite(closed) or not math.isfinite(profit):
            continue
        result = "win" if profit > 0 else "loss" if profit < 0 else "flat"
        try:
            entry = float(r["openPrice"]) if r.get("openPrice") is not None else None
            if result == "flat" and not (entry and math.isfinite(entry) and entry > 0 and entry == float(r["closePrice"])
                                         and 0 < float(r["openTimestamp"]) < closed <= now_ts):
                continue
        except (KeyError, TypeError, ValueError):
            if result == "flat":
                continue
            entry = None
        out.append(
            SettlementEvent(
                trade_id=str(r.get("id") or ""),
                asset=normalize_asset(r.get("asset") or ""),
                result=result,
                pnl=profit,
                raw=r,
                direction="CALL" if r.get("command") == 0 else "PUT",
                entry_price=entry,
            )
        )
    return out


class QuotexFeed:
    """Attach to a Playwright page; capture candle/settlement frames from websockets."""

    def __init__(self, page, store: CandleStore | None = None, max_settlements: int = 500, *,
                 tick_sink=None, track_ticks=False):
        self.page = page
        self.store = store or CandleStore()
        self._lock = threading.Lock()
        self._bars: dict[str, list[dict[str, Any]]] = {}
        self._open_receipts = deque(maxlen=100)
        self._settlements: deque[SettlementEvent] = deque(maxlen=max_settlements)
        self._attached = False
        self._last_ws_at: str | None = None
        self._ws_frame_count = 0
        self._cdp = None
        self._cdp_bound = False
        self._seen_settlement_ids: set[str] = set()
        self._last_tick: dict[str, tuple[float, float]] = {}
        self._forming: dict[str, dict[str, Any]] = {}
        self.tick_sink = tick_sink
        self._tick_times = {} if track_ticks else None

    def analysis_candles(self, asset: str, min_bars: int = 50) -> pd.DataFrame | None:
        """Closed history plus the forming tail expected by the signal pipeline.

        The store/archive remain closed-history sources; consumers remove only
        this forming tail, preserving the newest completed candle for analysis.
        """
        key = normalize_asset(asset)
        with self._lock:
            history = self.store.get(key, min_bars=1)
            forming = self._forming.get(key)
            forming = dict(forming) if forming is not None else None
        if forming is not None:
            tail = pd.DataFrame([forming]).set_index("timestamp")
            history = pd.concat([history, tail]) if history is not None else tail
            history = history[~history.index.duplicated(keep="last")].sort_index()
        if history is None or len(history) < min_bars:
            return None
        return history.copy()

    def last_price(self, asset: str, max_age_s: float = 5.0) -> float | None:
        """Most recent WebSocket tick price for the asset, or None if stale/unknown."""
        key = normalize_asset(asset)
        with self._lock:
            tick = self._last_tick.get(key)
        if not tick:
            return None
        ts, price = tick
        return price if (datetime.now(timezone.utc).timestamp() - ts) <= max_age_s else None

    def seconds_since_last_tick(self, asset: str | None = None) -> float | None:
        """Age of the newest tick for `asset` (or for any asset when None); None if none seen yet."""
        with self._lock:
            if asset is not None:
                key = normalize_asset(asset)
                tick = self._last_tick.get(key)
                if not tick:
                    return None
                newest = tick[0]
            else:
                if not self._last_tick:
                    return None
                newest = max(ts for ts, _ in self._last_tick.values())
        return datetime.now(timezone.utc).timestamp() - newest

    def tick_count(self, asset: str, cutoff: float) -> int | None:
        if self._tick_times is None:
            return None
        with self._lock:
            stamps = self._tick_times.get(normalize_asset(asset))
            return sum(cutoff - 60 < stamp <= cutoff for stamp in stamps) if stamps else None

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
                    self._last_ws_at = datetime.now(timezone.utc).isoformat()
                    self._ws_frame_count += 1
                    if response.get("opcode") == 2:  # binary frame, base64 encoded by CDP
                        import base64

                        self._ingest_binary(base64.b64decode(payload))
                        return
                    text = payload if isinstance(payload, str) else str(payload)
                    self._ingest_payload(text)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("cdp ws frame handler: %s", exc)

            self._cdp.on("Network.webSocketFrameReceived", on_frame)
            self._cdp_bound = True
            logger.info("QuotexFeed CDP Network.webSocketFrameReceived bound")
        except Exception as exc:  # noqa: BLE001
            logger.warning("QuotexFeed CDP WS bind failed (DOM fallback still ok): %s", exc)

    def _on_websocket(self, ws) -> None:
        def on_frame(payload: Any) -> None:
            self._last_ws_at = datetime.now(timezone.utc).isoformat()
            self._ws_frame_count += 1
            if isinstance(payload, (bytes, bytearray)):
                self._ingest_binary(bytes(payload))
            else:
                self._ingest_payload(payload if isinstance(payload, str) else str(payload))

        try:
            ws.on("framereceived", on_frame)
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
        if self.tick_sink:
            for asset, ts, price in parse_tick_frame(payload):
                self.tick_sink(asset, ts, price)
            return
        candles, settlements = ingest_json_payload(payload)
        for bar in candles:
            self._commit_candle(bar)
        for evt in settlements:
            with self._lock:
                self._settlements.append(evt)

    def _remember_open_receipts(self, data: bytes) -> None:
        if b'"openTimestamp"' not in data or b'"isDemo"' not in data:
            return
        try:
            rows = json.loads(data.lstrip(b"\x04"))
        except (ValueError, UnicodeError):
            return
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return
        now = datetime.now(timezone.utc).timestamp()
        for row in rows:
            try:
                if (row["isDemo"] != 1 or not row["id"] or row["command"] not in (0, 1)
                        or not now - 15 < float(row["openTimestamp"]) <= now + 3
                        or not float(row["closeTimestamp"]) > now
                        or not math.isfinite(float(row["openPrice"])) or float(row["openPrice"]) <= 0):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            with self._lock:
                self._open_receipts.append(row)

    def find_open_receipt(self, asset, side, amount, expiry, clicked_at):
        seconds = int(expiry.removesuffix("m")) * 60
        candidates = {}
        with self._lock:
            for row in self._open_receipts:
                try:
                    opened = float(row["openTimestamp"])
                    if (normalize_asset(row["asset"]) == normalize_asset(asset)
                            and row["command"] == (0 if side == "CALL" else 1)
                            and abs(float(row["amount"]) - amount) < .001
                            and clicked_at - 1 <= opened <= clicked_at + 8
                            and abs(float(row["closeTimestamp"]) - opened - seconds) <= 2):
                        candidates[str(row["id"])] = row
                except (KeyError, TypeError, ValueError):
                    continue
        return next(iter(candidates.values())) if len(candidates) == 1 else None

    def _ingest_binary(self, data: bytes) -> None:
        """Binary socket.io attachments: chart history used to seed candles (no warm-up wait)."""
        if self.tick_sink:
            for asset, ts, price in parse_tick_frame(data):
                self.tick_sink(asset, ts, price)
            return
        parsed = parse_history_frame(data)
        if parsed:
            self.seed_history(*parsed)
            return
        self._remember_open_receipts(data)
        closed = parse_closed_orders_frame(data)
        if closed:
            for evt in closed:
                with self._lock:
                    if evt.trade_id and evt.trade_id in self._seen_settlement_ids:
                        continue  # replayed history / second listener
                    if evt.trade_id:
                        self._seen_settlement_ids.add(evt.trade_id)
                    self._settlements.append(evt)
                self._journal_order(evt.raw)
                logger.info("Quotex settled %s %s %s pnl=%s", evt.asset, evt.direction, evt.result, evt.pnl)
            return
        for asset, ts, price in parse_tick_frame(data):
            self._apply_tick(asset, ts, price)

    def _apply_tick(self, asset: str, ts: float, price: float) -> None:
        """Aggregate ticks into 1m bars; closed bars go to the store, the forming bar stays here."""
        minute = pd.to_datetime(int(ts) // 60 * 60, unit="s", utc=True)
        with self._lock:
            prev = self._last_tick.get(asset)
            if self._tick_times is not None and (prev is None or (ts, price) != prev and ts >= prev[0]):
                stamps = self._tick_times.setdefault(asset, deque(maxlen=20000))
                while stamps and stamps[0] < ts - 60:
                    stamps.popleft()
                stamps.append(ts)
            if prev is None or ts >= prev[0]:
                self._last_tick[asset] = (ts, price)
            bar = self._forming.get(asset)
            if bar is not None and bar["timestamp"] == minute:
                bar["high"] = max(bar["high"], price)
                bar["low"] = min(bar["low"], price)
                bar["close"] = price
                bar["volume"] += 1.0
                return
            if bar is not None and minute < bar["timestamp"]:
                return  # late tick from an older minute
            closed = bar
            self._forming[asset] = {
                "timestamp": minute, "open": price, "high": price, "low": price, "close": price, "volume": 1.0,
            }
            if closed is not None:
                self._archive_bars(asset, [closed])
                rows = self._bars.setdefault(asset, [])
                rows.append(closed)
                df = pd.DataFrame(rows).drop_duplicates(subset=["timestamp"], keep="last").sort_values("timestamp")
                self._bars[asset] = df.tail(2000).to_dict("records")
                try:
                    self.store.update(asset, df.tail(2000).set_index("timestamp"))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("tick bar store update failed: %s", exc)

    def _journal_order(self, raw: dict[str, Any]) -> None:
        """Append every closed demo order Quotex reports to logs/quotex_orders.jsonl (ground truth)."""
        try:
            import os
            from pathlib import Path

            d = Path(os.environ.get("QUOTEX_ARCHIVE_DIR") or Path(__file__).resolve().parents[1] / "logs")
            d.mkdir(parents=True, exist_ok=True)
            with (d / "quotex_orders.jsonl").open("a") as fh:
                fh.write(json.dumps(raw, sort_keys=True) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.debug("order journal failed: %s", exc)

    def _archive_bars(self, asset: str, bars: list[dict[str, Any]]) -> None:
        """Append new closed bars to data/quotex_live/<asset>_1m.csv (the only real Quotex price data)."""
        try:
            from pathlib import Path

            import os

            d = Path(os.environ.get("QUOTEX_ARCHIVE_DIR") or Path(__file__).resolve().parents[1] / "data" / "quotex_live")
            d.mkdir(parents=True, exist_ok=True)
            f = d / f"{asset.lower()}_1m.csv"
            seen = self.__dict__.setdefault("_archived_ts", {}).setdefault(asset, set())
            if not seen and f.exists():
                with f.open() as fh:
                    next(fh, None)
                    seen.update(line.split(",", 1)[0] for line in fh)
            new = [b for b in bars if str(b["timestamp"]) not in seen]
            if not new:
                return
            write_header = not f.exists()
            with f.open("a") as fh:
                if write_header:
                    fh.write("timestamp,open,high,low,close,volume\n")
                for b in sorted(new, key=lambda x: x["timestamp"]):
                    fh.write(f"{b['timestamp']},{b['open']},{b['high']},{b['low']},{b['close']},{b['volume']}\n")
                    seen.add(str(b["timestamp"]))
        except Exception as exc:  # noqa: BLE001
            logger.debug("candle archive failed: %s", exc)

    def seed_history(self, asset: str, bars: list[dict[str, Any]]) -> None:
        """Merge historical closed bars into the asset's series and the candle store."""
        if not bars:
            return
        self._archive_bars(asset, bars)
        with self._lock:
            rows = self._bars.setdefault(asset, [])
            rows.extend(bars)
            df = pd.DataFrame(rows).drop_duplicates(subset=["timestamp"], keep="last").sort_values("timestamp")
            self._bars[asset] = df.tail(2000).to_dict("records")
            try:
                self.store.update(asset, df.tail(2000).set_index("timestamp"))
            except Exception as exc:  # noqa: BLE001
                logger.debug("history seed store update failed: %s", exc)
        logger.info("Seeded %s with %d historical 1m candles from Quotex", asset, len(bars))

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

    def poll_dom_fallback(self, asset: str | None = None) -> float | None:
        """Update candles and return a plausible current chart price when WS is quiet."""
        if self.page is None:
            return None
        try:
            price = self._scrape_last_price()
            if price is None:
                logger.debug("DOM candle fallback: no price for %s (WS last=%s)", asset, self._last_ws_at)
                return None
            sym = normalize_asset(asset) if asset else "UNKNOWN"
            if sym == "UNKNOWN":
                return None
            # The WebSocket is the source of truth: skip the DOM scrape while ticks are flowing, and reject any
            # scraped number that is not plausibly this pair's price (it once wrote "5.0" into live bars).
            if self.last_price(sym, max_age_s=10.0) is not None:
                return None
            ref = self.last_price(sym, max_age_s=900.0)
            if ref is None:
                with self._lock:
                    rows0 = self._bars.get(sym) or []
                    ref = float(rows0[-1]["close"]) if rows0 else None
            if ref is None or ref <= 0 or abs(price / ref - 1.0) > 0.01:
                logger.debug("DOM fallback rejected implausible price %s for %s (ref=%s)", price, sym, ref)
                return None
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
            return price
        except Exception as exc:  # noqa: BLE001
            logger.debug("DOM candle fallback failed: %s", exc)
            return None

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
            rows = self.page.locator(
                ".deals-list__item, .history-item, [class*='history-row'], [class*='deals-list'] tr"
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
