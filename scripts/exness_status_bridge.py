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

for _stream in (sys.stdout, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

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


def _norm_sym(symbol: str) -> str:
    return str(symbol or "").replace("/", "").replace("_", "").upper().rstrip("M")


def _read_ack_map(files_dirs: list[Path]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for d in files_dirs:
        src = d / "raflay_agent_ack.ini"
        if not src.exists():
            continue
        parsed: dict[str, str] = {}
        try:
            for line in src.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    parsed[k.strip()] = v.strip()
        except OSError:
            continue
        cmd_id = parsed.get("id")
        if cmd_id:
            out[cmd_id] = parsed
    return out


def import_status(files_dirs: list[Path]) -> dict | bool:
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
        logger.info("exness status -> runtime (%s)", raw.get("state"))
        return raw
    # Stale-safe heartbeat when EA not writing yet
    write_status(
        "exness",
        state="bridge_waiting",
        alerts=["Waiting for EA raflay_exness_status.json in MQL5/Files"],
        healthy=False,
    )
    return False


def _match_close_open_for_deal(ledger: Ledger, symbol: str, result: str, pnl: float, deal_id: str) -> bool:
    """If an open_trades row exists for this Exness symbol, close it so already_open never deadlocks."""
    norm = _norm_sym(symbol)
    if not norm:
        return False
    opens = ledger.list_open_trades("exness", exclude_dry_run=True)
    matches = [r for r in opens if _norm_sym(r.get("asset") or "") == norm]
    if not matches:
        return False
    matches.sort(key=lambda r: str(r.get("opened_at") or ""))
    row = matches[0]
    key = row["idempotency_key"]
    ledger.update_trade_result(
        key,
        result if result in {"win", "loss", "flat", "invalid"} else "invalid",
        float(pnl),
        extra={"reconciled_by_deal": deal_id, "closed_via": "exness_bridge_deal"},
    )
    logger.info("exness closed open_trade %s via deal %s (%s pnl=%.2f)", key, deal_id, result, pnl)
    return True


def reconcile_open_trades(
    files_dirs: list[Path],
    ledger: Ledger,
    status_raw: dict | None = None,
    *,
    flat_grace_seconds: float = 90.0,
    max_stale_seconds: float = 1800.0,
) -> int:
    """Clear stuck/rejected Exness open_trades rows so already_open/max_concurrent never deadlock."""
    opens = ledger.list_open_trades("exness", exclude_dry_run=True)
    if not opens:
        return 0
    acks = _read_ack_map(files_dirs)
    now = datetime.now(timezone.utc)
    ea_symbol = _norm_sym((status_raw or {}).get("symbol") or "")
    ea_open_count = None
    ea_total_open = None
    if isinstance(status_raw, dict):
        if status_raw.get("open_count") is not None:
            try:
                ea_open_count = int(status_raw["open_count"])
            except (TypeError, ValueError):
                ea_open_count = None
        if status_raw.get("total_open_count") is not None:
            try:
                ea_total_open = int(status_raw["total_open_count"])
            except (TypeError, ValueError):
                ea_total_open = None

    cleared = 0
    for row in opens:
        key = str(row.get("idempotency_key") or "")
        asset_norm = _norm_sym(row.get("asset") or "")
        age_s = 0.0
        opened_at = row.get("opened_at") or ""
        if opened_at:
            try:
                dt = datetime.fromisoformat(str(opened_at).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age_s = (now - dt).total_seconds()
            except ValueError:
                age_s = max_stale_seconds + 1

        ack = acks.get(key)
        if ack:
            ack_res = str(ack.get("result") or "").lower()
            if ack_res.startswith("rejected") or ack_res.startswith("ignored"):
                ledger.update_trade_result(
                    key,
                    "invalid",
                    0.0,
                    extra={"closed_via": "ea_ack_rejected", "ack_result": ack_res},
                )
                logger.info("exness cleared rejected open_trade %s (%s)", key, ack_res)
                cleared += 1
                continue

        ea_says_flat = (
            (ea_total_open is not None and ea_total_open == 0)
            or (ea_open_count is not None and ea_open_count == 0 and ea_symbol and ea_symbol == asset_norm)
        )
        if ea_says_flat and age_s >= flat_grace_seconds:
            ledger.update_trade_result(
                key,
                "invalid",
                0.0,
                extra={"closed_via": "ea_flat_reconcile", "age_s": round(age_s, 1)},
            )
            logger.info("exness cleared flat ghost open_trade %s (age=%.0fs)", key, age_s)
            cleared += 1
            continue

        expired = False
        exp_raw = row.get("expiry_at") or ""
        if exp_raw:
            try:
                exp_dt = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                expired = now >= exp_dt
            except ValueError:
                expired = False
        if expired or (not exp_raw and age_s >= max_stale_seconds):
            ledger.update_trade_result(
                key,
                "invalid",
                0.0,
                extra={"closed_via": "exness_stale_expiry", "age_s": round(age_s, 1)},
            )
            logger.info("exness expired stale open_trade %s (age=%.0fs)", key, age_s)
            cleared += 1
    return cleared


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
                    symbol = str(row.get("symbol") or row.get("asset") or "")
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
                        asset=symbol,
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
                        _match_close_open_for_deal(ledger, symbol, result, pnl, deal_id)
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
        status_raw = import_status(dirs)
        imported = import_deals(dirs, ledger)
        if imported:
            logger.info("imported %s exness deal(s)", imported)
        cleared = reconcile_open_trades(dirs, ledger, status_raw if isinstance(status_raw, dict) else None)
        if cleared:
            logger.info("cleared %s stale/rejected exness open trade(s)", cleared)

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
