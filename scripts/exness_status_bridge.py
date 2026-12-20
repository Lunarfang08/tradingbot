#!/usr/bin/env python3
"""Bridge Exness MT5 Files ↔ dashboard runtime status + ledger + emergency flag.

Polls MQL5/Files for:
  - raflay_exness_status.json  → logs/runtime/exness.json
  - raflay_exness_deals.csv    → ledger trades (idempotent on deal id)

Publishes:
  - logs/runtime/emergency.flag → MQL5/Files/raflay_emergency.stop (when shared emergency on)
  - dashboard desk filters → MQL5/Files/raflay_desk_controls.ini (confidence, move bps, assets, trading)
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, load_shared
from shared.desk_controls import publish_exness_desk_controls
from shared.emergency import EMERGENCY_FLAG, EXNESS_EMERGENCY_NAME, write_emergency_flags
from shared.ledger import Ledger
from shared.runtime_status import write_status

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("exness_bridge")


def discover_mt5_files_dirs() -> list[Path]:
    candidates: list[Path] = []
    home = Path.home()
    roots = [
        home / "Library/Application Support/net.metaquotes.wine.metatrader5",
        home / ".wine",
        ROOT / "logs" / "exness_mt5_files",  # optional manual drop folder
    ]
    # Native Windows MT5 stores EA files under AppData, not under the Wine paths.
    appdata = Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None
    if appdata is not None:
        roots.append(appdata / "MetaQuotes")
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("MQL5"):
            files = path / "Files"
            if files.is_dir():
                candidates.append(files)
        # FILE_COMMON path (EA dual-writes ticks/commands here)
        for path in root.rglob("Terminal/Common/Files"):
            if path.is_dir():
                candidates.append(path)
    # De-dupe preserving order
    seen: set[str] = set()
    out: list[Path] = []
    for p in candidates:
        key = str(p.resolve())
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def sync_emergency(files_dirs: list[Path]) -> None:
    shared = load_shared()
    active = bool(shared.get("emergency_stop")) or EMERGENCY_FLAG.exists()
    write_emergency_flags(active=active)
    for d in files_dirs:
        target = d / EXNESS_EMERGENCY_NAME
        try:
            if active:
                target.write_text("1\n", encoding="utf-8")
            elif target.exists():
                target.unlink()
        except OSError as exc:
            logger.debug("emergency sync %s: %s", target, exc)


def import_status(files_dirs: list[Path]) -> bool:
    for d in files_dirs:
        src = d / "raflay_exness_status.json"
        if not src.exists():
            continue
        try:
            raw = json.loads(src.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("bad status json %s: %s", src, exc)
            continue
        raw.setdefault("platform", "exness")
        raw.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
        write_status("exness", **{k: v for k, v in raw.items() if k != "platform"})
        logger.info("exness status → runtime (%s)", raw.get("state"))
        return True
    # Stale-safe heartbeat when EA not writing yet
    write_status(
        "exness",
        state="bridge_waiting",
        alerts=["Waiting for EA raflay_exness_status.json in MQL5/Files"],
        healthy=False,
    )
    return False


def import_deals(files_dirs: list[Path], ledger: Ledger) -> int:
    n = 0
    for d in files_dirs:
        src = d / "raflay_exness_deals.csv"
        if not src.exists():
            continue
        try:
            with src.open(newline="", encoding="utf-8") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    deal_id = str(row.get("deal_id") or row.get("deal") or "").strip()
                    if not deal_id:
                        continue
                    key = f"exness:deal:{deal_id}"
                    result = str(row.get("result") or "pending").lower()
                    try:
                        pnl = float(row.get("pnl") or 0)
                    except ValueError:
                        pnl = 0.0
                    try:
                        stake = float(row.get("volume") or row.get("stake") or 0)
                    except ValueError:
                        stake = 0.0
                    tid = ledger.record_trade(
                        platform="exness",
                        asset=str(row.get("symbol") or row.get("asset") or ""),
                        direction=str(row.get("direction") or row.get("side") or ""),
                        stake=stake,
                        result=result,
                        pnl=pnl,
                        reason="exness_bridge",
                        idempotency_key=key,
                        extra={"deal_id": deal_id, "raw": dict(row)},
                    )
                    if tid is not None:
                        n += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("deals import %s: %s", src, exc)
    return n


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll", type=float, default=5.0)
    ap.add_argument("--files-dir", type=Path, action="append", default=None)
    args = ap.parse_args()
    ledger = Ledger(ROOT / "logs" / "ledger.db")

    def tick() -> None:
        dirs = list(args.files_dir or []) or discover_mt5_files_dirs()
        if args.files_dir:
            dirs = [Path(p) for p in args.files_dir]
        if not dirs:
            # Ensure a drop folder exists for manual / Wine mounts
            drop = ROOT / "logs" / "exness_mt5_files"
            drop.mkdir(parents=True, exist_ok=True)
            dirs = [drop]
            logger.warning("No MT5 Files dir found; using %s", drop)
        sync_emergency(dirs)
        try:
            publish_exness_desk_controls(dirs)
        except Exception as exc:  # noqa: BLE001
            logger.debug("desk controls sync: %s", exc)
        import_status(dirs)
        imported = import_deals(dirs, ledger)
        if imported:
            logger.info("imported %s exness deal(s)", imported)

    if args.once:
        tick()
        return
    logger.info("Exness bridge running poll=%ss", args.poll)
    while True:
        try:
            tick()
        except Exception as exc:  # noqa: BLE001
            logger.exception("bridge tick failed: %s", exc)
        time.sleep(max(1.0, float(args.poll)))


if __name__ == "__main__":
    main()
