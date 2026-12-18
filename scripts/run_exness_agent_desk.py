#!/usr/bin/env python3
"""Exness agent desk = status bridge + Sentinel orchestrator (same path as Quotex/Binance).

The MT5 EA is executor-only (EntryMode=agent). This process:
  1) syncs desk controls / emergency / deals via the status bridge
  2) runs agents.orchestrator --platform exness --live-demo
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("exness_agent_desk")


def _bridge_loop(poll: float = 5.0) -> None:
    from scripts.exness_status_bridge import discover_mt5_files_dirs, import_deals, import_status, sync_emergency
    from shared.config_loader import load_env
    from shared.desk_controls import publish_exness_desk_controls
    from shared.ledger import Ledger

    load_env()
    ledger = Ledger(ROOT / "logs" / "ledger.db")
    while True:
        try:
            dirs = discover_mt5_files_dirs() or [ROOT / "logs" / "exness_mt5_files"]
            sync_emergency(dirs)
            publish_exness_desk_controls(dirs)
            import_status(dirs)
            import_deals(dirs, ledger)
        except Exception as exc:  # noqa: BLE001
            logger.exception("bridge tick failed: %s", exc)
        time.sleep(max(1.0, poll))


def main() -> int:
    t = threading.Thread(target=_bridge_loop, name="exness-bridge", daemon=True)
    t.start()
    logger.info("Exness bridge thread started; launching agent orchestrator")
    from agents.orchestrator import main as orch_main
    sys.argv = ["agents.orchestrator", "--platform", "exness", "--live-demo"]
    return int(orch_main() or 0)


if __name__ == "__main__":
    raise SystemExit(main())
