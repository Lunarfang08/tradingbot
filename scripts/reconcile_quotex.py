#!/usr/bin/env python3
"""Reconcile the ledger with Quotex's own closed-order journal (logs/quotex_orders.jsonl).

Quotex's record is the ground truth. Each ledger trade is matched to a journal order by open
time (+-20 s), asset and direction. Usage: python scripts/reconcile_quotex.py [--fix]
"""
import argparse, json, sqlite3, sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shared.ledger import Ledger  # noqa: E402
from quotex.feed import parse_closed_orders_frame  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--fix", action="store_true", help="rewrite wrong ledger rows")
    a = ap.parse_args()
    jf = ROOT / "logs" / "quotex_orders.jsonl"
    orders = {}
    if jf.exists():
        for line in jf.read_text().splitlines():
            try:
                r = json.loads(line); orders[r["id"]] = r
            except (ValueError, KeyError):
                continue
    db = sqlite3.connect(ROOT / "logs" / "ledger.db"); db.row_factory = sqlite3.Row
    ledger = Ledger(); bad = ok = missing = 0
    for t in db.execute("select * from trades where platform='quotex' order by id"):
        opened = datetime.fromisoformat(t["ts"].replace("Z", "+00:00")).timestamp()
        want_dir = 0 if str(t["direction"]).upper() == "CALL" else 1
        hit = next((o for o in orders.values() if abs(o["openTimestamp"] - opened) <= 20
                    and o["asset"].upper().replace("_OTC", "") == t["asset"] and o.get("command") == want_dir), None)
        if hit is None:
            missing += 1; print(f"#{t['id']} {t['asset']} {t['direction']} {t['result']}: no Quotex record in journal"); continue
        truth = "win" if hit["profit"] > 0 else "loss" if hit["profit"] < 0 else "invalid"
        if truth == "invalid":
            receipt = parse_closed_orders_frame(json.dumps([hit]), max_age_s=float("inf"))
            if receipt and receipt[0].result == "flat":
                truth = "flat"
        if t["result"] == truth and abs((t["pnl"] or 0) - hit["profit"]) < 0.01:
            ok += 1; continue
        bad += 1
        print(f"#{t['id']} {t['asset']} {t['direction']}: ledger={t['result']} {t['pnl']} -> Quotex={truth} {hit['profit']}" + ("  FIXED" if a.fix else ""))
        if a.fix:
            ledger.update_trade_result(t["idempotency_key"], truth, float(hit["profit"]))
    print(f"matched OK: {ok} | mismatched: {bad} | no journal record: {missing}")
    return 1 if bad and not a.fix else 0

sys.exit(main())
