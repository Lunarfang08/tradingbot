#!/usr/bin/env python3
"""Write reports/demo_validation/<platform>.json for quotex, binance, and exness."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.stats import platform_summary  # noqa: E402


def build_report(platform: str, *, since: datetime | None, target: int) -> dict:
    summary = platform_summary(platform, since=since)
    evaluated = int(summary.get("evaluated") or 0)
    accuracy = float(summary.get("accuracy_percent") or 0)
    target_met = evaluated >= target and accuracy > 95.0
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "platform": platform,
        "schema": "demo_validation_v1",
        "window_since": since.isoformat() if since else None,
        "target_entries": target,
        "target_met": target_met if platform == "quotex" else None,
        "transparency_only": platform != "quotex",
        "entries": int(summary.get("trades") or 0),
        "evaluated_settlements": evaluated,
        "wins": int(summary.get("wins") or 0),
        "losses": int(summary.get("losses") or 0),
        "invalids": int(summary.get("invalids") or 0),
        "pending": int(summary.get("pending") or 0),
        "settled_accuracy_percent": accuracy,
        "gross_pnl": summary.get("gross_pnl"),
        "net_pnl": summary.get("net_pnl"),
        "demo_gate": summary.get("demo_gate"),
        "pass_criteria_note": (
            "Quotex Stage B: accuracy >95% and evaluated >= target; "
            "Binance/Exness reports are transparency-only unless owner extends the gate."
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", choices=["quotex", "binance", "exness", "all"], default="all")
    ap.add_argument("--target", type=int, default=100)
    ap.add_argument("--since", type=str, default=None, help="ISO timestamp lower bound")
    args = ap.parse_args()
    since = datetime.fromisoformat(args.since.replace("Z", "+00:00")) if args.since else None
    out_dir = ROOT / "reports" / "demo_validation"
    out_dir.mkdir(parents=True, exist_ok=True)
    platforms = ["quotex", "binance", "exness"] if args.platform == "all" else [args.platform]
    for p in platforms:
        report = build_report(p, since=since, target=args.target)
        path = out_dir / f"{p}.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
