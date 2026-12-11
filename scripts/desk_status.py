#!/usr/bin/env python3
"""One-command desk status: healthy? last trades? settled accuracy? invalid rate?

Usage:
  python scripts/desk_status.py
  python scripts/desk_status.py --platform quotex
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.stats import desk_health_strip  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Sentinel Desk health strip")
    parser.add_argument("--platform", choices=["quotex", "binance", "exness", "all"], default="all")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    strip = desk_health_strip()
    if args.platform != "all":
        strip = {args.platform: strip.get(args.platform)}

    if args.json:
        print(json.dumps(strip, indent=2, default=str))
        return 0

    for name, h in strip.items():
        if not h:
            print(f"{name}: no heartbeat")
            continue
        alerts = h.get("alerts") or []
        flag = "OK" if h.get("healthy") else ("ALERT" if alerts else (h.get("state") or "?").upper())
        print(f"=== {name.upper()} [{flag}] ===")
        print(
            f"  state={h.get('state')} mode={h.get('mode')} dry_run={h.get('dry_run')} "
            f"opens={h.get('open_count')} updated={h.get('updated_at')}"
        )
        print(
            f"  settled_accuracy={h.get('settled_accuracy')}% on {h.get('settled_n')} "
            f"invalid_rate={h.get('invalid_rate')}% pending={h.get('pending')} invalids={h.get('invalids')}"
        )
        if h.get("ws_frames") is not None:
            print(f"  feed ws_frames={h.get('ws_frames')} last_ws={h.get('last_ws_at')}")
        sig = h.get("last_signal") or {}
        if sig:
            flat = sig.get("flat_voters") or []
            waiting = f" waiting={','.join(str(v) for v in flat)}" if flat else ""
            print(
                f"  last_signal {sig.get('asset')} {sig.get('side')} "
                f"gate={sig.get('gate')}{waiting}"
            )
        if alerts:
            print(f"  alerts: {', '.join(str(a) for a in alerts)}")
        last20 = h.get("last_20") or []
        if last20:
            print("  last trades (settled-relevant):")
            for r in last20[-10:]:
                print(
                    f"    {r.get('asset')} {r.get('direction')} -> {r.get('result')} pnl={r.get('pnl')}"
                )
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
