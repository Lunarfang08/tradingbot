#!/usr/bin/env python3
"""Why is the bot losing? Break settled trades down by trigger voter, regime, side, asset and confidence.
Usage: python scripts/analyze_losses.py [--since 2026-11-18]   (95% Wilson CIs; break-even from payout)"""
import argparse, json, math, sqlite3, sys
from collections import defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]

def wilson(w, n, z=1.96):
    if not n: return (float("nan"),) * 2
    p = w / n; d = 1 + z*z/n; c = p + z*z/(2*n); m = z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))
    return 100*(c-m)/d, 100*(c+m)/d

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--since", default=""); a = ap.parse_args()
    db = sqlite3.connect(ROOT / "logs" / "ledger.db", timeout=15); db.row_factory = sqlite3.Row
    groups = defaultdict(lambda: [0, 0, 0.0])
    total = [0, 0, 0.0]
    for t in db.execute("select * from trades where platform='quotex' and result in ('win','loss') and ts>=? order by id", (a.since,)):
        d = db.execute("select * from decisions where id=?", (t["decision_id"],)).fetchone()
        ctx = json.loads(d["context_json"] or "{}") if d else {}
        votes = db.execute("select * from agent_votes where decision_id=?", (t["decision_id"],)).fetchall()
        trig = "+".join(sorted(v["agent"] for v in votes if v["side"] != "FLAT")) or "?"
        conf = d["confidence"] if d else 0
        keys = {"voters": trig, "regime": ctx.get("regime", "?"), "side": t["direction"], "asset": t["asset"],
                "confidence": "<0.4" if conf < .4 else "0.4-0.6" if conf < .6 else "0.6-0.8" if conf < .8 else ">=0.8"}
        for k, v in keys.items():
            g = groups[(k, v)]; g[0] += t["result"] == "win"; g[1] += 1; g[2] += t["pnl"] or 0
        total[0] += t["result"] == "win"; total[1] += 1; total[2] += t["pnl"] or 0
    n = total[1]
    print(f"ALL: {total[0]}/{n} wins ({100*total[0]/max(n,1):.0f}%), net {total[2]:+.2f}   (break-even ~55.6% at 80% payout; ~54% at 85%)")
    for (k, v), (w, n, pnl) in sorted(groups.items()):
        lo, hi = wilson(w, n)
        flag = "" if n >= 30 else "  (too few to trust)"
        print(f"  {k:10s} {v:42s} {w:3d}/{n:<3d} {100*w/n:5.1f}% CI[{lo:4.1f},{hi:5.1f}] net {pnl:+.2f}{flag}")
main()
