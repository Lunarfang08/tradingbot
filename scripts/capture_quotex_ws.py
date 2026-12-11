#!/usr/bin/env python3
"""Capture Quotex WebSocket frames (redacted) for feed parser calibration.

Usage:
  source .venv/bin/activate
  python scripts/capture_quotex_ws.py --seconds 90

Writes JSONL under logs/quotex_ws/. Never logs email/password.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, load_quotex, load_shared  # noqa: E402
from shared.logging_utils import setup_logging  # noqa: E402
from shared.safety import assert_demo_only  # noqa: E402
from quotex.browser_session import QuotexSession, credentials_from_env  # noqa: E402

logger = logging.getLogger("capture_quotex_ws")
OUT_DIR = ROOT / "logs" / "quotex_ws"

REDACT_KEYS = re.compile(r"(password|token|secret|email|authorization|cookie)", re.I)


def _redact(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if REDACT_KEYS.search(str(k)):
                out[k] = "***"
            else:
                out[k] = _redact(v)
        return out
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    if isinstance(obj, str) and len(obj) > 2000:
        return obj[:2000] + "…"
    return obj


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture Quotex WS frames for calibration")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--max-frames", type=int, default=500)
    args = parser.parse_args()

    load_env()
    setup_logging("INFO")
    shared = load_shared()
    cfg = load_quotex()
    assert_demo_only(shared, cfg, "quotex")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = OUT_DIR / f"frames_{stamp}.jsonl"

    email, password = credentials_from_env()
    session = QuotexSession(cfg, email, password)
    count = 0

    def on_ws(ws):
        nonlocal count

        def on_frame(payload):
            nonlocal count
            if count >= args.max_frames:
                return
            text = payload if isinstance(payload, str) else str(payload)
            record = {"ts": datetime.now(timezone.utc).isoformat(), "len": len(text), "raw": text[:8000]}
            # Try structured redacted parse
            m = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
            if m:
                try:
                    record["json"] = _redact(json.loads(m.group(1)))
                except json.JSONDecodeError:
                    pass
            with out_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
            count += 1
            if count % 25 == 0:
                logger.info("captured %s frames → %s", count, out_path.name)

        try:
            ws.on("framereceived", lambda p: on_frame(p if isinstance(p, str) else str(p)))
        except Exception as exc:  # noqa: BLE001
            logger.debug("framereceived hook: %s", exc)

    try:
        page = session.start()
        page.on("websocket", on_ws)
        # Also tap CDP frames (sockets may already be open after CDP attach)
        try:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Network.enable")

            def on_cdp(params):
                nonlocal count
                if count >= args.max_frames:
                    return
                payload = ((params or {}).get("response") or {}).get("payloadData")
                if payload is None:
                    return
                on_ws_payload = payload if isinstance(payload, str) else str(payload)
                # reuse framereceived path via synthetic call
                record = {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "len": len(on_ws_payload),
                    "raw": on_ws_payload[:8000],
                    "via": "cdp",
                }
                m = re.search(r"(\{.*\}|\[.*\])", on_ws_payload, re.DOTALL)
                if m:
                    try:
                        record["json"] = _redact(json.loads(m.group(1)))
                    except json.JSONDecodeError:
                        pass
                with out_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(record, default=str) + "\n")
                count += 1

            cdp.on("Network.webSocketFrameReceived", on_cdp)
            logger.info("CDP Network.webSocketFrameReceived bound")
        except Exception as exc:  # noqa: BLE001
            logger.warning("CDP bind skipped: %s", exc)
        try:
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(1000)
        except Exception as exc:  # noqa: BLE001
            logger.debug("soft-refresh: %s", exc)
        logger.info("Capturing for %ss (demo). Interact with chart if needed.", args.seconds)
        deadline = time.time() + args.seconds
        while time.time() < deadline and count < args.max_frames:
            page.wait_for_timeout(1000)
        logger.info("Done. frames=%s file=%s", count, out_path)
        return 0
    except Exception:  # noqa: BLE001
        logger.exception("capture failed")
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
