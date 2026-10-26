#!/usr/bin/env python3
"""Stage A Quotex harness — require ≥200 evaluated trades or exit non-zero.

Usage:
  python scripts/run_stage_a_quotex.py --csv data/sample_eurusd_1m.csv --asset EURUSD
  python scripts/run_stage_a_quotex.py --csv data/eurusd_1m_30d.csv --min-trades 200

Honest accuracy is reported; this script does NOT claim a protocol pass unless
evaluated_trades ≥ min and accuracy > 95.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quotex.backtest import simulate  # noqa: E402
from shared.config_loader import load_env, load_quotex  # noqa: E402
from shared.reporting import compute_metrics, write_report  # noqa: E402


def _load_ohlcv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    rename = {c: c.lower() for c in df.columns}
    df = df.rename(columns=rename)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.set_index("timestamp")
    elif "time" in df.columns:
        df["time"] = pd.to_datetime(df["time"], utc=True, errors="coerce")
        df = df.set_index("time")
    need = {"open", "high", "low", "close"}
    if not need.issubset(df.columns):
        raise SystemExit(f"CSV missing columns {need - set(df.columns)}")
    return df.sort_index()


def main() -> int:
    parser = argparse.ArgumentParser(description="Quotex Stage A accuracy harness")
    parser.add_argument("--csv", required=True, help="OHLCV CSV (≥30d / enough bars for ≥200 trades)")
    parser.add_argument("--asset", default="EURUSD")
    parser.add_argument("--payout", type=float, default=80.0)
    parser.add_argument("--min-trades", type=int, default=200)
    parser.add_argument("--min-accuracy", type=float, default=95.0, help="Gate threshold (exclusive >)")
    parser.add_argument("--allow-short", action="store_true", help="Do not fail if < min-trades (report only)")
    parser.add_argument("--step", type=int, default=1, help="Bar step for faster scans on huge CSVs")
    parser.add_argument("--max-bars", type=int, default=0, help="Optional cap on bars used (0=all)")
    args = parser.parse_args()

    load_env()
    cfg = load_quotex()
    path = Path(args.csv)
    if not path.is_absolute():
        path = ROOT / path
    if not path.exists():
        print(f"FAIL: CSV not found: {path}", file=sys.stderr)
        print("Provide ≥30 days of 1m OHLCV under data/ (see docs/ACCURACY_PROTOCOL.md).", file=sys.stderr)
        return 2

    df = _load_ohlcv(path)
    if args.max_bars and len(df) > args.max_bars:
        df = df.iloc[: args.max_bars]
    span_days = 0.0
    if len(df) >= 2:
        try:
            span_days = (df.index[-1] - df.index[0]).total_seconds() / 86400.0
        except Exception:  # noqa: BLE001
            span_days = 0.0

    trades = simulate(df, cfg, args.asset, payout_percent=args.payout, step=args.step)
    run_id = datetime.now(timezone.utc).strftime("stageA_%Y%m%dT%H%M%SZ")
    notes = (
        f"Stage A backtest csv={path.name} bars={len(df)} span_days≈{span_days:.1f} "
        f"min_trades_gate={args.min_trades}"
    )
    out = write_report(run_id, "quotex", trades if not trades.empty else pd.DataFrame(), cfg, notes=notes)
    metrics = compute_metrics(trades if not trades.empty else pd.DataFrame(), platform="quotex", notes=notes)

    print(f"Report → {out}")
    print(f"Bars: {len(df)} | span_days≈{span_days:.1f}")
    print(
        f"Evaluated: {metrics.evaluated_trades} | Accuracy: {metrics.accuracy_percent:.4f}% "
        f"| Wins/Losses: {metrics.wins}/{metrics.losses}"
    )

    failures: list[str] = []
    if span_days < 30 and len(df) < 30 * 24 * 60 * 0.5:
        print(
            f"WARN: history window short (span_days≈{span_days:.1f}). "
            "Protocol prefers ≥30 calendar days of 1m candles."
        )
    if metrics.evaluated_trades < args.min_trades:
        msg = (
            f"FAIL: evaluated_trades={metrics.evaluated_trades} < required {args.min_trades}. "
            "Use a longer CSV or loosen strategy filters for Stage A collection."
        )
        if args.allow_short:
            print("WARN:", msg)
        else:
            failures.append(msg)
    elif metrics.accuracy_percent <= args.min_accuracy:
        failures.append(
            f"FAIL: accuracy {metrics.accuracy_percent:.4f}% is not > {args.min_accuracy}% "
            f"(protocol gate). Honest report written; do not claim Stage A pass."
        )
    else:
        print(
            f"PASS Stage A gates: accuracy {metrics.accuracy_percent:.4f}% > {args.min_accuracy}% "
            f"on {metrics.evaluated_trades} trades."
        )

    for f in failures:
        print(f, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
