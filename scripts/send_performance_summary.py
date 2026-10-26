#!/usr/bin/env python3
"""Send daily/weekly Telegram performance summaries from ledger / trade CSVs.

Honors config/shared.yaml telegram.daily_summary / weekly_summary.

Usage:
  python scripts/send_performance_summary.py --period daily --platform quotex
  python scripts/send_performance_summary.py --period weekly --platform all
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, load_shared  # noqa: E402
from shared.ledger import Ledger  # noqa: E402
from shared.reporting import compute_metrics  # noqa: E402
from shared.telegram_notify import TelegramNotifier  # noqa: E402


def _trades_for(platform: str, since: datetime) -> pd.DataFrame:
    ledger = Ledger()
    rows = ledger.trades_df_rows(platform)
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    if df.empty:
        logs = ROOT / "logs"
        paths = sorted(logs.glob(f"{platform}_trades_*.csv")) if logs.exists() else []
        if not paths:
            return pd.DataFrame()
        df = pd.read_csv(paths[-1])
    if df.empty:
        return pd.DataFrame()
    # Prefer settled_at / timestamp when present
    ts_col = "timestamp" if "timestamp" in df.columns else ("settled_at" if "settled_at" in df.columns else None)
    if ts_col:
        df = df.copy()
        df["timestamp"] = pd.to_datetime(df[ts_col], utc=True, errors="coerce")
        df = df[df["timestamp"].isna() | (df["timestamp"] >= since)]
    return df


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--period", choices=["daily", "weekly"], default="daily")
    parser.add_argument("--platform", default="all", help="quotex|binance|all")
    args = parser.parse_args()

    load_env()
    shared = load_shared()
    tg_cfg = shared.get("telegram", {}) or {}
    if args.period == "daily" and not tg_cfg.get("daily_summary", True):
        print("daily_summary disabled in config")
        return 0
    if args.period == "weekly" and not tg_cfg.get("weekly_summary", True):
        print("weekly_summary disabled in config")
        return 0

    notify = TelegramNotifier(
        os.getenv("TELEGRAM_BOT_TOKEN"),
        os.getenv("TELEGRAM_CHAT_ID"),
        enabled=bool(tg_cfg.get("enabled", True)),
    )
    days = 1 if args.period == "daily" else 7
    since = datetime.now(timezone.utc) - timedelta(days=days)
    platforms = ["quotex", "binance"] if args.platform == "all" else [args.platform]

    for platform in platforms:
        trades = _trades_for(platform, since)
        metrics = compute_metrics(trades, platform=platform, notes=f"{args.period} summary")
        payload = {
            "evaluated": metrics.evaluated_trades,
            "accuracy_pct": metrics.accuracy_percent,
            "wins": metrics.wins,
            "losses": metrics.losses,
            "invalids": metrics.invalids,
            "net_pnl": metrics.net_pnl,
            "max_dd": metrics.max_drawdown,
            "profit_factor": metrics.profit_factor,
        }
        if args.period == "daily":
            notify.notify_daily_summary(platform, payload)
        else:
            notify.notify_weekly_summary(platform, payload)
        print(platform, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
