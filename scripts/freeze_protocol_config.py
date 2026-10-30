#!/usr/bin/env python3
"""Snapshot frozen configs under reports/ for Stage A/B evidence packages.

Usage:
  python scripts/freeze_protocol_config.py --tag stageB_start
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = [
    "config/agents.yaml",
    "config/weights.yaml",
    "config/quotex.yaml",
    "config/binance.yaml",
    "config/shared.yaml",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="freeze")
    parser.add_argument("--platform", default="protocol")
    args = parser.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "reports" / args.platform / f"{args.tag}_{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    copied = []
    for rel in CONFIGS:
        src = ROOT / rel
        if not src.exists():
            continue
        dest = out / src.name
        shutil.copy2(src, dest)
        copied.append(src.name)

    meta = {
        "tag": args.tag,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": copied,
        "notes": (
            "Frozen config snapshot for accuracy protocol. "
            "Stage B demo must use the same files without drift."
        ),
    }
    (out / "config_snapshot.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"Froze {len(copied)} configs → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
