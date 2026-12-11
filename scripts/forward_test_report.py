#!/usr/bin/env python3
"""Quotex demo forward-test tracker. Reads settled trades from the ledger and reports
accuracy vs break-even with a 95% confidence interval.  Usage: python scripts/forward_test_report.py [--since 2026-11-18]
"""
import argparse, math, sys, sqlite3
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shared.ledger import Ledger  # noqa: E402

def wilson(w, n, z=1.96):
    if not n: return float("nan"), float("nan")
    p = w / n; d = 1 + z*z/n; c = p + z*z/(2*n); m = z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))
    return 100*(c-m)/d, 100*(c+m)/d

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--since", default="", help="ISO date; only count trades on/after")
    ap.add_argument("--target", type=int, default=100); a = ap.parse_args()
    rows = [r for r in Ledger().trades_df_rows("quotex") if str(r.get("ts", "")) >= a.since]
    s = [r for r in rows if str(r.get("result", "")).lower() in ("win", "loss")]
    inv = [r for r in rows if str(r.get("result", "")).lower() == "invalid"]
    w = sum(1 for r in s if str(r["result"]).lower() == "win"); n = len(s)
    pays = [float(r["payout"]) for r in s if r.get("payout")]
    payout = (sum(pays)/len(pays)) if pays else 80.0
    be = 100/(1+payout/100); lo, hi = wilson(w, n)
    pnl = sum(float(r.get("pnl") or 0) for r in s)
    print(f"Settled trades: {n}/{a.target} needed | wins {w} | invalid {len(inv)} | net P/L {pnl:+.2f}")
    if n:
        print(f"Accuracy: {100*w/n:.1f}%  95% CI [{lo:.1f}, {hi:.1f}]  break-even at {payout:.0f}% payout: {be:.1f}%")
        if n < a.target: print("Too few trades to conclude anything yet.")
        elif lo > be: print("RESULT: statistically above break-even.")
        else: print("RESULT: no proven edge (CI includes break-even).")
        print("Protocol gate (>95%): " + ("PASS" if n >= a.target and 100*w/n > 95 else "NOT MET"))
main()
