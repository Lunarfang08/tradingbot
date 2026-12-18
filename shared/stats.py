"""Aggregate trade logs + accuracy + live status for the dashboard."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any

import pandas as pd

from shared.runtime_status import read_all

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
REPORTS = ROOT / "reports"

DASHBOARD_TZ = ZoneInfo("Asia/Karachi")


def _today() -> str:
    return datetime.now(DASHBOARD_TZ).date().isoformat()


def _is_today(value: Any) -> bool:
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp):
            return False
        stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
        return stamp.tz_convert(DASHBOARD_TZ).date().isoformat() == _today()
    except (TypeError, ValueError):
        return False


def _today_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if _is_today(r.get("ts") or r.get("timestamp"))]


def _window_rows(rows: list[dict], since: datetime | None) -> list[dict]:
    if since is None:
        return _today_rows(rows)
    times = pd.to_datetime([r.get("ts") or r.get("timestamp") for r in rows], utc=True, errors="coerce", format="mixed")
    return [row for row, stamp in zip(rows, times) if stamp >= since]


def _trade_window(rows: list[dict], since: datetime | None) -> list[dict]:
    window = _window_rows(rows, since)
    if since is None:
        return window
    return [row for row in window if not _trade_extra(row).get("dry_run")]


def _trade_extra(row):
    value = row.get("extra_json") or row.get("extra")
    try:
        return json.loads(value) if isinstance(value, str) and value else {}
    except (TypeError, ValueError):
        return {}


def _fee_unknown(row):
    return (row.get("platform") == "binance" and row.get("result") in {"win", "loss", "flat"}
            and not _trade_extra(row).get("fees_complete"))


def _daily_accuracy(rows: list[dict]) -> dict:
    wins = sum(r.get("result") == "win" for r in rows)
    losses = sum(r.get("result") == "loss" for r in rows)
    n = wins + losses
    return {"evaluated": n, "wins": wins, "losses": losses,
            "accuracy_percent": round(wins / n * 100, 2) if n else 0.0,
            "net_pnl": None if any(_fee_unknown(r) for r in rows) else round(sum(_safe_float(r.get("pnl")) for r in rows), 4),
            "total_trades": len(rows)}


def _today_heartbeats() -> dict:
    hearts = {}
    metric_keys = {"settled_accuracy", "settled_n", "invalid_rate", "pending", "invalids", "last_20"}
    for name, hb in read_all().items():
        if not hb:
            hearts[name] = hb
        elif not _is_today(hb.get("updated_at")):
            hearts[name] = {"platform": name, "state": "no_activity_today"}
        else:
            clean = dict(hb)
            clean["health"] = {k: v for k, v in (hb.get("health") or {}).items() if k not in metric_keys}
            hearts[name] = clean
    return hearts


# From docs/ACCURACY_PROTOCOL.md
ACCURACY_TARGET = 95.0  # must be STRICTLY greater than 95 to pass
STAGE_A_MIN_TRADES = 200
STAGE_B_MIN_TRADES = 100


def _read_trade_csvs(platform: str | None = None) -> pd.DataFrame:
    if not LOGS.exists():
        return pd.DataFrame()
    pattern = f"{platform}_trades_*.csv" if platform else "*_trades_*.csv"
    frames: list[pd.DataFrame] = []
    for path in sorted(LOGS.glob(pattern)):
        try:
            df = pd.read_csv(path)
            df["source_file"] = path.name
            if "timestamp" not in df:
                continue
            df = df[df["timestamp"].map(_is_today)]
            frames.append(df)
        except Exception:  # noqa: BLE001
            continue
    if not frames:
        return pd.DataFrame()
    combined = pd.concat(frames, ignore_index=True)
    columns = [c for c in combined.columns if c != "source_file"]
    return combined.drop_duplicates(subset=columns) if columns else combined


def _latest_report(platform: str) -> dict[str, Any] | None:
    base = REPORTS / platform
    if not base.exists():
        return None
    runs = sorted([p for p in base.iterdir() if p.is_dir()], reverse=True)
    for run in runs:
        summary = run / "summary.json"
        if summary.exists():
            data = json.loads(summary.read_text(encoding="utf-8"))
            data["run_id"] = run.name
            return data
    return None


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _profit_factor(pnls: list[float]) -> float:
    gains = sum(p for p in pnls if p > 0)
    losses = abs(sum(p for p in pnls if p < 0))
    if losses == 0:
        return 999.0 if gains > 0 else 0.0
    return round(gains / losses, 4)


def _avg(vals: list[float]) -> float:
    return round(sum(vals) / len(vals), 4) if vals else 0.0


def _gate(accuracy: float, evaluated: int, min_trades: int) -> dict[str, Any]:
    """Acceptance gate: accuracy must be > 95% AND enough settled trades."""
    enough = evaluated >= min_trades
    passes = enough and accuracy > ACCURACY_TARGET
    if evaluated == 0:
        status = "no_data"
        label = "No settled demo trades yet"
    elif not enough:
        status = "collecting"
        label = f"Collecting sample ({evaluated}/{min_trades})"
    elif passes:
        status = "passing"
        label = f"PASSING (>{ACCURACY_TARGET}% on {evaluated} trades)"
    else:
        status = "failing"
        label = f"BELOW TARGET (need >{ACCURACY_TARGET}%)"
    return {
        "status": status,
        "label": label,
        "passes": passes,
        "target_percent": ACCURACY_TARGET,
        "min_trades": min_trades,
        "evaluated": evaluated,
        "progress_percent": round(min(100.0, evaluated / min_trades * 100.0), 1) if min_trades else 0.0,
    }


def platform_summary(platform: str, *, since: datetime | None = None) -> dict[str, Any]:
    from shared.ledger import Ledger
    rows = Ledger().trades_df_rows(platform)
    # Ledger is authoritative; repeated CSV exports can contain the same trades.
    if rows or since is not None:
        df = pd.DataFrame(_trade_window(rows, since)).rename(columns={"ts": "timestamp", "extra_json": "extra"})
    else:
        df = _read_trade_csvs(platform)
    report = None  # Historical backtests are outside today's forward-demo view.
    runtime = _today_heartbeats().get(platform)

    empty = {
        "platform": platform,
        "trades": 0,
        "wins": 0,
        "losses": 0,
        "pending": 0,
        "invalids": 0,
        "evaluated": 0,
        "accuracy_percent": 0.0,
        "win_rate": 0.0,
        "net_pnl": 0.0, "gross_pnl": 0.0, "fees_missing": 0, "verified_net_pnl": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "max_drawdown": 0.0,
        "profit_factor": 0.0,
        "avg_win": 0.0,
        "avg_loss": 0.0,
        "recent": [],
        "latest_report": report,
        "runtime": runtime,
        "demo_gate": _gate(0.0, 0, STAGE_B_MIN_TRADES),
        "backtest_gate": None,
    }

    if df.empty:
        backtest_acc = float((report or {}).get("accuracy_percent") or 0)
        backtest_n = int((report or {}).get("evaluated_trades") or 0)
        empty["backtest_gate"] = _gate(backtest_acc, backtest_n, STAGE_A_MIN_TRADES) if report else None
        if report:
            empty["backtest_accuracy"] = backtest_acc
            empty["backtest_trades"] = backtest_n
        return empty

    results = df.get("result", pd.Series(dtype=str)).astype(str).str.lower()
    pnls = df.get("pnl", pd.Series([0] * len(df))).map(_safe_float)
    wins = int((results == "win").sum())
    losses = int((results == "loss").sum())
    pending = int(results.isin(["pending", ""]).sum())
    invalids = int((results == "invalid").sum())
    evaluated = wins + losses
    accuracy = (wins / evaluated * 100.0) if evaluated else 0.0
    net = float(pnls.sum())
    win_pnls = [p for p in pnls.tolist() if p > 0]
    loss_pnls = [p for p in pnls.tolist() if p < 0]
    gross_profit = float(sum(win_pnls))
    gross_loss = float(sum(loss_pnls))

    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls.tolist():
        equity += p
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    records = df.fillna("").to_dict(orient="records")
    missing = sum(_fee_unknown(r) for r in records)
    gross = sum(_safe_float(_trade_extra(r).get("gross_pnl", r.get("pnl"))) for r in records)
    verified_net = sum(_safe_float(r.get("pnl")) for r in records if not _fee_unknown(r))
    recent = records[-25:]
    for row in recent:
        extra = _trade_extra(row)
        row["entry_review"] = extra.get("entry_review")
        row["fees_missing"] = _fee_unknown(row)
    backtest_acc = float((report or {}).get("accuracy_percent") or 0)
    backtest_n = int((report or {}).get("evaluated_trades") or 0)

    return {
        "platform": platform,
        "trades": int(len(df)),
        "wins": wins,
        "losses": losses,
        "pending": pending,
        "invalids": invalids,
        "evaluated": evaluated,
        "accuracy_percent": round(accuracy, 2),
        "win_rate": round(accuracy, 2),
        "net_pnl": None if missing else round(net, 4),
        "fees_missing": missing, "gross_pnl": round(gross, 4), "verified_net_pnl": round(verified_net, 4),
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
        "max_drawdown": round(max_dd, 4),
        "profit_factor": _profit_factor(pnls.tolist()),
        "avg_win": _avg(win_pnls),
        "avg_loss": _avg(loss_pnls),
        "recent": recent,
        "latest_report": report,
        "runtime": runtime,
        "demo_gate": _gate(accuracy, evaluated, STAGE_B_MIN_TRADES),
        "backtest_accuracy": backtest_acc,
        "backtest_trades": backtest_n,
        "backtest_gate": _gate(backtest_acc, backtest_n, STAGE_A_MIN_TRADES) if report else None,
    }


def scan_live_signals() -> list[dict[str, Any]]:
    """Evaluate possible CALL/PUT setups on available candle CSVs (real-time monitor)."""
    from shared.config_loader import load_quotex
    from shared.signals import Side, evaluate

    cfg = load_quotex()
    strategy = cfg.get("strategy", {})
    signals: list[dict[str, Any]] = []
    data_dir = ROOT / "data"
    candidates = list(data_dir.glob("*.csv")) if data_dir.exists() else []
    # Also allow latest runtime candle dumps
    runtime_candles = ROOT / "logs" / "candles"
    if runtime_candles.exists():
        candidates.extend(runtime_candles.glob("*.csv"))

    assets = cfg.get("assets", ["EURUSD"])
    for path in candidates:
        try:
            df = pd.read_csv(path)
            df = df.rename(columns={c: c.lower() for c in df.columns})
            if "timestamp" in df.columns:
                df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
                df = df.set_index("timestamp")
            if len(df) < 60 or not isinstance(df.index, pd.DatetimeIndex) or not _is_today(df.index[-1]):
                continue
            stem = path.stem.upper()
            asset = "UNKNOWN"
            for candidate in ("EURUSD", "GBPUSD", "USDJPY", "BTCUSDT", "ETHUSDT", "BTC/USDT", "ETH/USDT"):
                key = candidate.replace("/", "")
                if key in stem.replace("/", "").replace("_", ""):
                    asset = candidate if "/" in candidate else key
                    break
            if asset == "UNKNOWN":
                asset = path.stem.split("_")[0].upper()
            closed = df.iloc[:-1] if len(df) > 60 else df
            sig = evaluate(closed, strategy, binary=True)
            last = closed.iloc[-1]
            signals.append(
                {
                    "source": path.name,
                    "asset": asset,
                    "side": sig.side.value,
                    "reason": sig.reason,
                    "rsi": round(float(sig.rsi), 2) if sig.rsi is not None else None,
                    "ema_fast": round(float(sig.ema_fast), 6) if sig.ema_fast is not None else None,
                    "ema_slow": round(float(sig.ema_slow), 6) if sig.ema_slow is not None else None,
                    "last_close": round(float(last["close"]), 6),
                    "actionable": sig.side in {Side.CALL, Side.PUT},
                    "scanned_at": datetime.now(timezone.utc).isoformat(),
                }
            )
        except Exception as exc:  # noqa: BLE001
            signals.append(
                {
                    "source": path.name,
                    "asset": path.stem,
                    "side": "ERROR",
                    "reason": str(exc),
                    "actionable": False,
                    "scanned_at": datetime.now(timezone.utc).isoformat(),
                }
            )
    # Prefer actionable first
    signals.sort(key=lambda s: (not s.get("actionable"), s.get("asset", "")))
    return signals


def _equity_series(platform: str | None = None, limit: int = 60, *, since: datetime | None = None) -> list[dict[str, Any]]:
    from shared.ledger import Ledger

    rows = _trade_window(Ledger().trades_df_rows(platform), since)
    settled = [r for r in rows if str(r.get("result", "")).lower() in {"win", "loss"}]
    equity = 0.0
    series: list[dict[str, Any]] = []
    for r in settled[-limit:]:
        equity += float(r.get("pnl") or 0)
        series.append(
            {
                "ts": r.get("ts"),
                "equity": round(equity, 4),
                "pnl": float(r.get("pnl") or 0),
                "result": r.get("result"),
                "asset": r.get("asset"),
            }
        )
    return series


def agent_desk_payload(*, since: datetime | None = None) -> dict[str, Any]:
    """Sentinel Desk live panel: decisions, votes, open trades, ledger accuracy."""
    from shared.event_log import recent
    from shared.ledger import Ledger

    ledger = Ledger()
    decisions = _window_rows(ledger.recent_decisions(limit=40), since)
    enriched = []
    regime_stats: dict[str, dict[str, int]] = {}
    for d in decisions:
        votes = ledger.recent_votes(int(d["id"]))
        row = dict(d)
        row["votes"] = votes
        if (d.get("llm_reason") or "").startswith("demo_review:"):
            row["llm_review"] = json.loads(d.get("context_json") or "{}").get("review", "pending")
        elif d.get("gate_reason") == "agent_entry":
            row["llm_review"] = json.loads(d.get("context_json") or "{}").get("review")
        enriched.append(row)
        regime = d.get("regime") or "unknown"
        bucket = regime_stats.setdefault(regime, {"approved": 0, "rejected": 0, "total": 0})
        bucket["total"] += 1
        if d.get("gate_action") == "approved":
            bucket["approved"] += 1
        else:
            bucket["rejected"] += 1

    open_trades = ledger.list_open_trades()
    daily_trades = _trade_window(ledger.trades_df_rows(), since)
    ledger_acc = {
        "quotex": _daily_accuracy([r for r in daily_trades if r.get("platform") == "quotex"]),
        "binance": _daily_accuracy([r for r in daily_trades if r.get("platform") == "binance"]),
        "all": _daily_accuracy(daily_trades),
    }
    hearts = _today_heartbeats()
    qx_hb = hearts.get("quotex") or {}
    bn_hb = hearts.get("binance") or {}
    bot_alive = False
    active_platform = None
    for name, hb in (("binance", bn_hb), ("quotex", qx_hb)):
        ts = hb.get("updated_at")
        if not ts:
            continue
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds()
            if age < 45 and hb.get("state") == "running":
                bot_alive = True
                active_platform = name
                break
        except Exception:  # noqa: BLE001
            pass
    # Prefer equity for the desk that is currently running
    equity_platform = active_platform or "binance"
    return {
        "decisions": enriched[:25],
        "open_trades": open_trades,
        "regime_stats": regime_stats,
        "ledger_accuracy": ledger_acc,
        "heartbeats": hearts,
        "events": _window_rows(recent(60), since),
        "equity_curve": _equity_series(equity_platform, 80, since=since),
        "equity_platform": equity_platform,
        "active_platform": active_platform,
        "bot_alive": bot_alive,
        "hint": (
            None
            if bot_alive
            else "Desk is not running. Example: python -m agents.orchestrator --platform binance"
        ),
    }


def desk_health_strip(*, since: datetime | None = None) -> dict[str, Any]:
    """One-screen health: feed, dry vs live, invalid rate, settled accuracy, alerts."""
    from datetime import timedelta

    from shared.halts import classify_alert, get_halt
    from shared.ledger import Ledger

    hearts = _today_heartbeats()
    opens = Ledger().list_open_trades(exclude_dry_run=True)
    now = datetime.now(timezone.utc)
    out: dict[str, Any] = {}
    for name in ("quotex", "binance", "exness"):
        hb = hearts.get(name) or {}
        health = hb.get("health") or {}
        alerts = list(hb.get("alerts") or [])
        summary = platform_summary(name, since=since)
        summary_24h = platform_summary(name, since=now - timedelta(hours=24))
        invalid_rate = round(float(summary.get("invalids") or 0) / max(int(summary.get("trades") or 0), 1) * 100, 2)
        feed = health.get("feed") or {}
        last_sig = (hb.get("last_signal") or {})
        gate = last_sig.get("gate")
        halt = get_halt(name) or {}
        halt_reason = halt.get("reason") or health.get("halt_reason")
        for label in (
            classify_alert(halt_reason, gate),
            classify_alert(None, gate),
        ):
            if label and label not in alerts:
                alerts.append(label)
        if name == "quotex":
            if int(feed.get("ws_frames") or 0) == 0 and hb.get("state") == "running":
                if "quotex_ws_silent_dom_fallback" not in alerts:
                    alerts.append("quotex_ws_silent_dom_fallback")
            if gate in {"stake_unverified", "entry_missing", "payout_below_min", "asset_mismatch"}:
                alerts.append(f"quotex_{gate}")
            if gate == "refusing_live_account" or "live_refuse" in alerts:
                if "live_refuse" not in alerts:
                    alerts.append("live_refuse")
        if name == "binance" and int(health.get("ghost_dry_opens") or 0) > 0:
            if not any(str(a).startswith("binance_ghost") for a in alerts):
                alerts.append(f"binance_ghost_dry_opens:{health.get('ghost_dry_opens')}")
        # Stale heartbeat (>5 min) is unhealthy for any platform that previously reported
        updated = hb.get("updated_at")
        stale = False
        if updated:
            try:
                age = (now - datetime.fromisoformat(str(updated).replace("Z", "+00:00"))).total_seconds()
                stale = age > 300
                if stale and "status_stale" not in alerts:
                    alerts.append("status_stale")
            except Exception:  # noqa: BLE001
                pass
        out[name] = {
            "state": hb.get("state"),
            "updated_at": hb.get("updated_at"),
            "dry_run": hb.get("dry_run", health.get("dry_run")),
            "mode": hb.get("mode") or health.get("mode"),
            "open_count": sum(r.get("platform") == name for r in opens) if name != "exness" else int(hb.get("open_count") or 0),
            "ws_frames": feed.get("ws_frames"),
            "last_ws_at": feed.get("last_ws_at"),
            "settled_accuracy": summary.get("accuracy_percent", 0),
            "settled_n": summary.get("evaluated", 0),
            "accuracy_24h": summary_24h.get("accuracy_percent", 0),
            "settled_n_24h": summary_24h.get("evaluated", 0),
            "invalid_rate": invalid_rate,
            "pending": summary.get("pending", 0),
            "invalids": summary.get("invalids", 0),
            "last_20": summary.get("recent", [])[-20:],
            "alerts": alerts,
            "halt_reason": halt_reason,
            "last_signal": last_sig,
            "healthy": hb.get("state") == "running" and not alerts and not stale,
        }
    return out


def _local_trade_stamp(value: Any) -> pd.Timestamp | None:
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp):
            return None
        stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
        return stamp.tz_convert(DASHBOARD_TZ)
    except (TypeError, ValueError):
        return None


def _history_trade_row(row: dict[str, Any]) -> dict[str, Any]:
    extra = _trade_extra(row)
    stamp = _local_trade_stamp(row.get("ts") or row.get("timestamp"))
    result = str(row.get("result") or "").lower()
    return {
        "id": row.get("id"),
        "timestamp": row.get("ts") or row.get("timestamp"),
        "date": stamp.date().isoformat() if stamp is not None else None,
        "time_local": stamp.strftime("%H:%M:%S") if stamp is not None else None,
        "platform": row.get("platform") or "",
        "asset": row.get("asset") or "",
        "direction": row.get("direction") or "",
        "expiry": row.get("expiry") or "",
        "stake": _safe_float(row.get("stake")),
        "payout": _safe_float(row.get("payout")),
        "entry_price": row.get("entry_price"),
        "result": result,
        "pnl": _safe_float(row.get("pnl")),
        "reason": row.get("reason") or "",
        "bar_time": row.get("bar_time") or "",
        "idempotency_key": row.get("idempotency_key") or "",
        "dry_run": bool(extra.get("dry_run")),
        "entry_review": extra.get("entry_review"),
        "fees_missing": _fee_unknown({**row, "result": result}),
    }


def _summarize_history(rows: list[dict[str, Any]]) -> dict[str, Any]:
    wins = sum(1 for r in rows if r.get("result") == "win")
    losses = sum(1 for r in rows if r.get("result") == "loss")
    pending = sum(1 for r in rows if r.get("result") in {"pending", ""})
    invalids = sum(1 for r in rows if r.get("result") == "invalid")
    flats = sum(1 for r in rows if r.get("result") == "flat")
    evaluated = wins + losses
    fee_unknown = any(r.get("fees_missing") for r in rows if r.get("result") in {"win", "loss", "flat"})
    pnls = [_safe_float(r.get("pnl")) for r in rows]
    return {
        "total_trades": len(rows),
        "wins": wins,
        "losses": losses,
        "pending": pending,
        "invalids": invalids,
        "flats": flats,
        "evaluated": evaluated,
        "accuracy_percent": round(wins / evaluated * 100, 2) if evaluated else 0.0,
        "net_pnl": None if fee_unknown else round(sum(pnls), 4),
        "gross_profit": round(sum(p for p in pnls if p > 0), 4),
        "gross_loss": round(sum(p for p in pnls if p < 0), 4),
    }


def trade_history_payload(
    *,
    platform: str | None = None,
    result: str | None = None,
    asset: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    include_dry_run: bool = True,
    limit: int = 500,
    offset: int = 0,
) -> dict[str, Any]:
    """Full ledger trade history (all dates). Live dashboard views stay session/today scoped."""
    from shared.ledger import Ledger

    raw = Ledger().trades_df_rows(platform or None)
    trades = [_history_trade_row(row) for row in raw]
    if not include_dry_run:
        trades = [t for t in trades if not t.get("dry_run")]

    platforms = sorted({t["platform"] for t in trades if t["platform"]})
    assets = sorted({t["asset"] for t in trades if t["asset"]})
    results = sorted({t["result"] for t in trades if t["result"]})
    dates = sorted({t["date"] for t in trades if t["date"]}, reverse=True)

    filtered = trades
    if platform:
        filtered = [t for t in filtered if t["platform"] == platform]
    if result:
        wanted = result.lower()
        filtered = [t for t in filtered if t["result"] == wanted]
    if asset:
        needle = asset.strip().upper()
        filtered = [t for t in filtered if needle in str(t["asset"]).upper()]
    if date_from:
        filtered = [t for t in filtered if t["date"] and t["date"] >= date_from]
    if date_to:
        filtered = [t for t in filtered if t["date"] and t["date"] <= date_to]

    # Newest first for the operator history table
    filtered = sorted(
        filtered,
        key=lambda t: (t.get("timestamp") or "", t.get("id") or 0),
        reverse=True,
    )
    limit = max(1, min(int(limit or 500), 2000))
    offset = max(0, int(offset or 0))
    page = filtered[offset : offset + limit]

    by_date: dict[str, dict[str, Any]] = {}
    for row in filtered:
        day = row.get("date") or "unknown"
        bucket = by_date.setdefault(day, {"date": day, "trades": 0, "wins": 0, "losses": 0, "net_pnl": 0.0})
        bucket["trades"] += 1
        if row.get("result") == "win":
            bucket["wins"] += 1
        elif row.get("result") == "loss":
            bucket["losses"] += 1
        bucket["net_pnl"] = round(bucket["net_pnl"] + _safe_float(row.get("pnl")), 4)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "timezone": str(DASHBOARD_TZ),
        "persisted": True,
        "source": "ledger",
        "filters": {
            "platform": platform,
            "result": result,
            "asset": asset,
            "date_from": date_from,
            "date_to": date_to,
            "include_dry_run": include_dry_run,
            "limit": limit,
            "offset": offset,
        },
        "available": {
            "platforms": platforms,
            "assets": assets,
            "results": results,
            "dates": dates,
        },
        "summary": _summarize_history(filtered),
        "all_time": _summarize_history(trades),
        "by_date": [by_date[d] for d in sorted(by_date, reverse=True)],
        "total_matched": len(filtered),
        "returned": len(page),
        "trades": page,
    }


def dashboard_payload(*, since: datetime | None = None) -> dict[str, Any]:
    from shared.config_loader import load_binance, load_quotex, load_shared, load_yaml

    shared = load_shared()
    quotex = load_quotex()
    binance = load_binance()
    platforms = {
        "quotex": platform_summary("quotex", since=since),
        "binance": platform_summary("binance", since=since),
        "exness": platform_summary("exness", since=since),
    }
    qx = platforms["quotex"]
    total_pnl = sum(p["net_pnl"] for p in platforms.values()) if all(p["net_pnl"] is not None for p in platforms.values()) else None
    total_trades = sum(p["trades"] for p in platforms.values())
    total_loss = sum(p["gross_loss"] for p in platforms.values())
    live_signals = scan_live_signals()
    actionable = [s for s in live_signals if s.get("actionable")]
    desk = agent_desk_payload(since=since)
    gate_config = load_yaml("config/agents.yaml").get("meta_gate", {})
    meta_comparison = {}
    if gate_config.get("shadow") or gate_config.get("enabled"):
        from agents.meta.dashboard import gate_comparison
        from shared.ledger import DEFAULT_DB

        meta_comparison = gate_comparison(DEFAULT_DB, since)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stats_date": _today(),
        "stats_timezone": str(DASHBOARD_TZ),
        "stats_since": since.isoformat() if since is not None else None,
        "safety": {
            "allow_live_trading": bool(shared.get("allow_live_trading", False)),
            "trading_enabled": bool(shared.get("trading_enabled", False)),
            "emergency_stop": bool(shared.get("emergency_stop", False)),
            "quotex_mode": quotex.get("account_mode", "demo"),
            "quotex_dry_run": bool(quotex.get("dry_run", True)),
            "binance_testnet": bool(binance.get("use_testnet", False)),
            "binance_demo": bool(binance.get("use_demo", False)),
        },
        "accuracy": {
            "target_percent": ACCURACY_TARGET,
            "must_be_strictly_above": True,
            "demo": {
                "accuracy_percent": qx["accuracy_percent"],
                "evaluated": qx["evaluated"],
                "wins": qx["wins"],
                "losses": qx["losses"],
                "gate": qx["demo_gate"],
                "formula": "wins / settled trades × 100 (Quotex demo forward test)",
                "platform": "quotex",
            },
            "binance_demo": {
                "accuracy_percent": platforms["binance"]["accuracy_percent"],
                "evaluated": platforms["binance"]["evaluated"],
                "wins": platforms["binance"]["wins"],
                "losses": platforms["binance"]["losses"],
                "net_pnl": platforms["binance"]["net_pnl"],
                "gate": platforms["binance"]["demo_gate"],
                "formula": "wins / settled trades × 100 (Binance demo Spot)",
                "platform": "binance",
            },
            "backtest": {
                "accuracy_percent": qx.get("backtest_accuracy", 0),
                "evaluated": qx.get("backtest_trades", 0),
                "gate": qx.get("backtest_gate"),
                "run_id": (qx.get("latest_report") or {}).get("run_id"),
                "formula": "wins / settled trades × 100 (Stage A historical)",
            },
            "how_well": {
                "net_pnl": qx["net_pnl"],
                "profit_factor": qx["profit_factor"],
                "avg_win": qx["avg_win"],
                "avg_loss": qx["avg_loss"],
                "max_drawdown": qx["max_drawdown"],
                "pending": qx["pending"],
            },
        },
        "live": {
            "possible_setups": actionable,
            "all_scans": live_signals[:12],
            "actionable_count": len(actionable),
            "bot_heartbeats": _today_heartbeats(),
        },
        "agent_desk": desk,
        "desk_health": desk_health_strip(since=since),
        "meta_comparison": meta_comparison,
        "totals": {
            "trades": total_trades,
            "net_pnl": round(total_pnl, 4) if total_pnl is not None else None,
            "total_loss": round(total_loss, 4),
            "demo_accuracy": qx["accuracy_percent"],
        },
        "platforms": platforms,
    }
