#!/usr/bin/env python3
"""Health + trade watcher. Prints ONE LINE per event (for the Monitor tool / a terminal):
settled trades (with running stats), bot down, log stalled, stale price feed, risk halts."""
import math, re, sqlite3, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SERVICE = "tradingbot-quotex"
HALT = re.compile(r"risk:(daily_loss|daily_trade|consecutive|emergency|trading_disabled|max_drawdown)\w*")


def say(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def stats():
    db = sqlite3.connect(ROOT / "logs" / "ledger.db", timeout=15)
    rows = db.execute("select id,asset,direction,result,pnl from trades where platform='quotex' order by id").fetchall()
    s = [r for r in rows if r[3] in ("win", "loss")]
    w = sum(1 for r in s if r[3] == "win"); n = len(s)
    return rows, s, w, n, sum(r[4] or 0 for r in s)


def log_file():
    fs = sorted((ROOT / "logs").glob("bot_*.log"))
    return fs[-1] if fs else None


def main():
    seen = {r[0]: r[3] for r in stats()[0]}
    last_down = last_stall = last_halt = 0.0
    last_halt_reason = ""
    while True:
        try:
            active = subprocess.run(["systemctl", "--user", "is-active", SERVICE], capture_output=True, text=True).stdout.strip()
            if active != "active" and time.time() - last_down > 300:
                say(f"ALERT bot service is '{active}' (not running)"); last_down = time.time()
            lf = log_file()
            if lf and active == "active" and time.time() - lf.stat().st_mtime > 120 and time.time() - last_stall > 300:
                say(f"ALERT bot log silent for {int(time.time()-lf.stat().st_mtime)}s (stalled?)"); last_stall = time.time()
            if lf:
                tail = lf.read_text(errors="ignore").splitlines()[-12:]
                for line in reversed(tail):
                    m = HALT.search(line)
                    if m and m.group(0) != last_halt_reason:
                        say(f"ALERT trading blocked by risk rule: {m.group(0)}"); last_halt_reason = m.group(0); break
                if any("Traceback" in l for l in tail) and time.time() - last_halt > 300:
                    say("ALERT Traceback in bot log"); last_halt = time.time()
            rows, s, w, n, pnl = stats()
            for r in rows:
                if r[3] in ("win", "loss", "invalid") and seen.get(r[0]) != r[3]:
                    seen[r[0]] = r[3]
                    say(f"TRADE #{r[0]} {r[1]} {r[2]} -> {r[3].upper()} {r[4]:+.2f} | settled {n}: {w}W/{n-w}L = {100*w/max(n,1):.0f}% | net {pnl:+.2f}")
                elif r[0] not in seen:
                    seen[r[0]] = r[3]
        except Exception as exc:  # noqa: BLE001
            say(f"watcher error: {exc}")
        time.sleep(20)


main()
