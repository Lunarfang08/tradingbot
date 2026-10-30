"""Aggregate trade logs + accuracy + live status for the dashboard."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from shared.runtime_status import read_all

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / "logs"
REPORTS = ROOT / "reports"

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
            frames.append(df)
        except Exception:  # noqa: BLE001
            continue
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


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


def platform_summary(platform: str) -> dict[str, Any]:
    df = _read_trade_csvs(platform)
    report = _latest_report(platform)
    runtime = read_all().get(platform)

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
        "net_pnl": 0.0,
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

    recent = df.tail(25).fillna("").to_dict(orient="records")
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
        "net_pnl": round(net, 4),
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
            if len(df) < 60:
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


def _equity_series(platform: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
    from shared.ledger import Ledger

    rows = Ledger().trades_df_rows(platform)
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


def agent_desk_payload() -> dict[str, Any]:
    """Sentinel Desk live panel: decisions, votes, open trades, ledger accuracy."""
    from shared.event_log import recent
    from shared.ledger import Ledger

    ledger = Ledger()
    decisions = ledger.recent_decisions(limit=40)
    enriched = []
    regime_stats: dict[str, dict[str, int]] = {}
    for d in decisions:
        votes = ledger.recent_votes(int(d["id"]))
        row = dict(d)
        row["votes"] = votes
        enriched.append(row)
        regime = d.get("regime") or "unknown"
        bucket = regime_stats.setdefault(regime, {"approved": 0, "rejected": 0, "total": 0})
        bucket["total"] += 1
        if d.get("gate_action") == "approved":
            bucket["approved"] += 1
        else:
            bucket["rejected"] += 1

    open_trades = ledger.list_open_trades()
    ledger_acc = {
        "quotex": ledger.accuracy_stats("quotex"),
        "binance": ledger.accuracy_stats("binance"),
        "all": ledger.accuracy_stats(None),
    }
    hearts = read_all()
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
        "events": recent(60),
        "equity_curve": _equity_series(equity_platform, 80),
        "equity_platform": equity_platform,
        "active_platform": active_platform,
        "bot_alive": bot_alive,
        "hint": (
            None
            if bot_alive
            else "Desk is not running. Example: python -m agents.orchestrator --platform binance --live-demo"
        ),
    }


def desk_health_strip() -> dict[str, Any]:
    """One-screen health: feed, dry vs live, invalid rate, settled accuracy, alerts."""
    hearts = read_all()
    out: dict[str, Any] = {}
    for name in ("quotex", "binance"):
        hb = hearts.get(name) or {}
        health = hb.get("health") or {}
        alerts = list(hb.get("alerts") or [])
        summary = platform_summary(name)
        invalid_rate = health.get("invalid_rate")
        if invalid_rate is None and summary.get("trades"):
            invalid_rate = round(
                float(summary.get("invalids") or 0) / max(int(summary.get("trades") or 1), 1) * 100,
                2,
            )
        feed = health.get("feed") or {}
        if name == "quotex":
            if int(feed.get("ws_frames") or 0) == 0 and hb.get("state") == "running":
                if "quotex_ws_silent_dom_fallback" not in alerts:
                    alerts.append("quotex_ws_silent_dom_fallback")
            last_sig = (hb.get("last_signal") or {})
            if last_sig.get("gate") in {"stake_unverified", "entry_missing", "payout_below_min", "asset_mismatch"}:
                alerts.append(f"quotex_{last_sig.get('gate')}")
        if name == "binance" and int(health.get("ghost_dry_opens") or 0) > 0:
            if not any(str(a).startswith("binance_ghost") for a in alerts):
                alerts.append(f"binance_ghost_dry_opens:{health.get('ghost_dry_opens')}")
        out[name] = {
            "state": hb.get("state"),
            "updated_at": hb.get("updated_at"),
            "dry_run": hb.get("dry_run", health.get("dry_run")),
            "mode": hb.get("mode") or health.get("mode"),
            "open_count": health.get("open_count", 0),
            "ws_frames": feed.get("ws_frames"),
            "last_ws_at": feed.get("last_ws_at"),
            "settled_accuracy": health.get("settled_accuracy", summary.get("accuracy_percent")),
            "settled_n": health.get("settled_n", summary.get("evaluated")),
            "invalid_rate": invalid_rate,
            "pending": health.get("pending", summary.get("pending")),
            "invalids": health.get("invalids", summary.get("invalids")),
            "last_20": health.get("last_20") or summary.get("recent", [])[-20:],
            "alerts": alerts,
            "healthy": hb.get("state") == "running" and not alerts,
        }
    return out


def dashboard_payload() -> dict[str, Any]:
    from shared.config_loader import load_binance, load_quotex, load_shared

    shared = load_shared()
    quotex = load_quotex()
    binance = load_binance()
    platforms = {
        "quotex": platform_summary("quotex"),
        "binance": platform_summary("binance"),
        "exness": platform_summary("exness"),
    }
    qx = platforms["quotex"]
    total_pnl = sum(p["net_pnl"] for p in platforms.values())
    total_trades = sum(p["trades"] for p in platforms.values())
    total_loss = sum(p["gross_loss"] for p in platforms.values())
    live_signals = scan_live_signals()
    actionable = [s for s in live_signals if s.get("actionable")]
    desk = agent_desk_payload()

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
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
            "bot_heartbeats": read_all(),
        },
        "agent_desk": desk,
        "desk_health": desk_health_strip(),
        "totals": {
            "trades": total_trades,
            "net_pnl": round(total_pnl, 4),
            "total_loss": round(total_loss, 4),
            "demo_accuracy": qx["accuracy_percent"],
        },
        "platforms": platforms,
    }
