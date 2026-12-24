"""File bridge between the Python Exness agent desk and the MT5 EA.

EA writes:  raflay_exness_tick.json   (live bid/ask/mid)
Agent writes: raflay_agent_command.ini (BUY/SELL approve)
EA writes:  raflay_agent_ack.ini      (last consumed command id)

If the EA tick is stale, read_live_quote() falls back to Binance public prices
for crypto (and Binance FX synthetics when available) so the agent desk can
still evaluate setups safely.
"""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DROP = ROOT / "logs" / "exness_mt5_files"
TICK_NAME = "raflay_exness_tick.json"
CMD_NAME = "raflay_agent_command.ini"
ACK_NAME = "raflay_agent_ack.ini"
STATUS_NAME = "raflay_exness_status.json"

logger = logging.getLogger(__name__)

# Exness symbol → Binance spot proxy for agent price feed when EA ticks are missing.
_SYMBOL_PROXY = {
    "BTCUSDM": "BTC/USDT",
    "BTCUSD": "BTC/USDT",
    "ETHUSDM": "ETH/USDT",
    "ETHUSD": "ETH/USDT",
    "BNBUSDM": "BNB/USDT",
    "BNBUSDT": "BNB/USDT",
    "SOLUSDM": "SOL/USDT",
    "XRPUSDM": "XRP/USDT",
    "EURUSD": "EUR/USDT",
    "EURUSDM": "EUR/USDT",
    "GBPUSD": "GBP/USDT",
    "GBPUSDM": "GBP/USDT",
    # USDJPY is not on Binance spot — derived via BTC cross in fetch_proxy_quote.
    "USDJPY": "__BTC_CROSS_USDJPY__",
    "USDJPYM": "__BTC_CROSS_USDJPY__",
}

_ccxt_exchange = None


def discover_mt5_files_dirs() -> list[Path]:
    from scripts.exness_status_bridge import discover_mt5_files_dirs as _discover

    dirs = _discover()
    DROP.mkdir(parents=True, exist_ok=True)
    if DROP not in dirs:
        dirs = [DROP, *dirs]
    return dirs


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_sym(symbol: str) -> str:
    return str(symbol or "").replace("/", "").replace("_", "").upper()


def _symbol_match(want: str, have: str) -> bool:
    if not want or not have:
        return True
    w, h = _norm_sym(want), _norm_sym(have)
    if w == h:
        return True
    if w.rstrip("M") == h.rstrip("M"):
        return True
    return w + "M" == h or w == h + "M"


def read_ea_status() -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_mtime = 0.0
    for folder in discover_mt5_files_dirs():
        path = folder / STATUS_NAME
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mtime = path.stat().st_mtime
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict) and mtime >= best_mtime:
            best_mtime = mtime
            best = {**data, "_mtime": mtime, "_age_s": time.time() - mtime}
    return best


def read_tick(symbol: str | None = None, *, max_age_s: float = 20.0) -> dict[str, Any] | None:
    """Latest tick from EA. Uses file mtime when embedded ts is unreliable."""
    best: dict[str, Any] | None = None
    best_age = 1e9
    want = _norm_sym(symbol or "")
    now = time.time()
    for folder in discover_mt5_files_dirs():
        path = folder / TICK_NAME
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mtime = path.stat().st_mtime
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        sym = _norm_sym(str(data.get("symbol") or ""))
        if want and sym and not _symbol_match(want, sym):
            continue
        try:
            ts = float(data.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        # Prefer mtime — MT5 TimeCurrent can drift vs wall clock on Wine.
        age_mtime = now - mtime
        age_ts = (now - ts) if 1e9 < ts < now + 3600 else age_mtime
        age = min(age_mtime, age_ts) if age_ts >= 0 else age_mtime
        if age < best_age:
            best_age = age
            best = {**data, "_age_s": age, "_path": str(path), "_source": "mt5_ea"}
    if best is None or best_age > max_age_s:
        return None
    return best


def _binance() -> Any:
    global _ccxt_exchange
    if _ccxt_exchange is not None:
        return _ccxt_exchange
    import ccxt

    _ccxt_exchange = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    return _ccxt_exchange


def proxy_pair(symbol: str) -> str | None:
    return _SYMBOL_PROXY.get(_norm_sym(symbol))


def _quote_from_last(symbol: str, last: float, *, source: str, proxy_pair: str, ts: float | None = None) -> dict[str, Any] | None:
    if last <= 0 or not math.isfinite(last):
        return None
    # Tiny synthetic spread — keeps has_book true without inventing edge.
    bid = last
    ask = last * 1.00001
    mid = 0.5 * (bid + ask)
    return {
        "symbol": symbol,
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "last": last,
        "ts": ts if ts else time.time(),
        "_age_s": 0.0,
        "_source": source,
        "_proxy_pair": proxy_pair,
    }


def fetch_proxy_quote(symbol: str) -> dict[str, Any] | None:
    """Public Binance ticker used when EA ticks are missing (agent evaluation only)."""
    pair = proxy_pair(symbol)
    if not pair:
        return None
    try:
        ex = _binance()
        if pair == "__BTC_CROSS_USDJPY__":
            # USDJPY ≈ BTCJPY / BTCUSDT (spot cross; agent feed only).
            btc_jpy = ex.fetch_ticker("BTC/JPY")
            btc_usd = ex.fetch_ticker("BTC/USDT")
            jpy_last = float(btc_jpy.get("last") or 0)
            usd_last = float(btc_usd.get("last") or 0)
            if jpy_last <= 0 or usd_last <= 0:
                return None
            last = jpy_last / usd_last
            ts_ms = btc_usd.get("timestamp") or btc_jpy.get("timestamp")
            return _quote_from_last(
                symbol,
                last,
                source="proxy:BTCJPY/BTCUSDT",
                proxy_pair="BTCJPY/BTCUSDT",
                ts=(ts_ms / 1000.0) if ts_ms else None,
            )
        ticker = ex.fetch_ticker(pair)
    except Exception as exc:  # noqa: BLE001
        logger.debug("exness proxy quote failed %s -> %s: %s", symbol, pair, exc)
        return None
    last = float(ticker.get("last") or 0)
    bid = float(ticker.get("bid") or last or 0)
    ask = float(ticker.get("ask") or last or 0)
    if last <= 0 and bid > 0 and ask > 0:
        last = 0.5 * (bid + ask)
    if last <= 0:
        return None
    if bid <= 0:
        bid = last
    if ask <= 0:
        ask = last
    if ask < bid:
        ask = bid
    if ask == bid:
        ask = bid * 1.00001
    mid = 0.5 * (bid + ask)
    ts = ticker.get("timestamp")
    return {
        "symbol": symbol,
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "last": last,
        "ts": (ts / 1000.0) if ts else time.time(),
        "_age_s": 0.0,
        "_source": f"proxy:{pair}",
        "_proxy_pair": pair,
    }


def fetch_proxy_ohlcv(symbol: str, timeframe: str = "15m", limit: int = 220):
    """Fetch OHLCV candles from Binance public market data for Exness strategy evaluation."""
    import pandas as pd

    pair = proxy_pair(symbol)
    if not pair:
        return None
    try:
        ex = _binance()
        if pair == "__BTC_CROSS_USDJPY__":
            jpy_bars = ex.fetch_ohlcv("BTC/JPY", timeframe, limit=limit)
            usd_bars = ex.fetch_ohlcv("BTC/USDT", timeframe, limit=limit)
            if not jpy_bars or not usd_bars:
                return None
            dj = pd.DataFrame(jpy_bars, columns=["ts", "open", "high", "low", "close", "volume"]).set_index("ts")
            du = pd.DataFrame(usd_bars, columns=["ts", "open", "high", "low", "close", "volume"]).set_index("ts")
            idx = dj.index.intersection(du.index)
            if len(idx) < 50:
                return None
            df = pd.DataFrame(
                {
                    "open": dj.loc[idx, "open"] / du.loc[idx, "open"],
                    "high": dj.loc[idx, "high"] / du.loc[idx, "low"],
                    "low": dj.loc[idx, "low"] / du.loc[idx, "high"],
                    "close": dj.loc[idx, "close"] / du.loc[idx, "close"],
                    "volume": du.loc[idx, "volume"],
                },
                index=pd.to_datetime(idx, unit="ms", utc=True),
            )
            return df.dropna()
        rows = ex.fetch_ohlcv(pair, timeframe, limit=limit)
        if not rows:
            return None
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
        return df.set_index("ts")
    except Exception as exc:  # noqa: BLE001
        logger.debug("exness proxy ohlcv failed %s -> %s: %s", symbol, pair, exc)
        return None


def read_live_quote(symbol: str, *, max_age_s: float = 20.0) -> dict[str, Any] | None:
    """EA tick first; Binance proxy fallback so the agent desk never starves for price."""
    tick = read_tick(symbol, max_age_s=max_age_s)
    if tick:
        return tick
    return fetch_proxy_quote(symbol)


def write_entry_command(
    *,
    side: str,
    symbol: str,
    command_id: str,
    confidence: float = 0.0,
    move_bps: float | None = None,
    reason: str = "agent",
) -> list[str]:
    """Approve one demo entry for the EA (consumed once)."""
    side_u = str(side).upper()
    if side_u in {"CALL", "BUY"}:
        action = "BUY"
    elif side_u in {"PUT", "SELL"}:
        action = "SELL"
    else:
        raise ValueError(f"unsupported side: {side}")
    lines = (
        f"id={command_id}\n"
        f"action={action}\n"
        f"symbol={symbol}\n"
        f"confidence={float(confidence):.4f}\n"
        f"move_bps={'' if move_bps is None else f'{float(move_bps):.4f}'}\n"
        f"reason={reason}\n"
        f"ts={_now()}\n"
    )
    written: list[str] = []
    for folder in discover_mt5_files_dirs():
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / CMD_NAME
            tmp = folder / f"{CMD_NAME}.tmp"
            tmp.write_text(lines, encoding="utf-8")
            tmp.replace(path)
            written.append(str(path))
        except OSError:
            continue
    return written


def clear_entry_command() -> None:
    for folder in discover_mt5_files_dirs():
        path = folder / CMD_NAME
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


def read_acks() -> dict[str, dict[str, str]]:
    """Return map of command_id -> parsed ack dict across all MT5 Files dirs."""
    out: dict[str, dict[str, str]] = {}
    for folder in discover_mt5_files_dirs():
        path = folder / ACK_NAME
        if not path.exists():
            continue
        parsed: dict[str, str] = {}
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    parsed[k.strip()] = v.strip()
        except OSError:
            continue
        cmd_id = parsed.get("id")
        if cmd_id:
            out[cmd_id] = parsed
    return out


def read_ack() -> dict[str, str]:
    for folder in discover_mt5_files_dirs():
        path = folder / ACK_NAME
        if not path.exists():
            continue
        out: dict[str, str] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
            if out:
                return out
        except OSError:
            continue
    return {}
