"""Report forward paper results using the local ledger, with no broker or API calls."""
import argparse
import sqlite3
import random
from statistics import mean
from collections import defaultdict
from datetime import date, datetime, time, timezone
from pathlib import Path


def report(database, since):
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='demo_paper'").fetchone():
            return []
        rows = db.execute("""SELECT * FROM demo_paper WHERE opened>=?
                          ORDER BY coalesce(closed,opened),id""", (since,)).fetchall()
    groups = defaultdict(list)
    for row in rows:
        day = datetime.fromtimestamp(row["opened"], timezone.utc).date()
        groups[(day, row["platform"], row["arm"])].append(row)
    summaries = []
    for key, samples in sorted(groups.items()):
        settled = [r["pnl"] for r in samples if r["pnl"] is not None]
        equity = peak = dd = 0.0
        for pnl in settled:
            equity += pnl
            peak = max(peak, equity)
            dd = max(dd, peak - equity)
        summaries.append((*key, len(settled), sum(p > 0 for p in settled),
                          sum(p < 0 for p in settled), equity, equity / len(settled) if settled else None,
                          dd, sum(r["result"] == "open" for r in samples),
                          sum(r["result"] == "missing_quotes" for r in samples)))
    return summaries


def validation(database, since, now):
    """Only finalized UTC sessions in the frozen v2 protocol count toward promotion."""
    cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='demo_opportunities'").fetchone():
            return [], [], {}, []
        seen_days = db.execute("""
            SELECT DISTINCT platform,date(ts,'unixepoch') day FROM demo_opportunities
            WHERE ts>=? AND ts<?
        """, (since, cutoff)).fetchall()
        rows = db.execute("""
            SELECT * FROM demo_paper WHERE substr(arm,1,3)='v2_' AND opened>=? AND opened<?
            ORDER BY coalesce(closed,opened),id
        """, (since, cutoff)).fetchall()
        execution = db.execute("""
            SELECT t.platform,t.asset,t.direction,
                   CASE WHEN t.platform='quotex' THEN coalesce(CAST(
                        json_extract(t.extra_json,'$.payout') AS REAL),json_extract(d.context_json,'$.payout')) END payout,
                   CASE WHEN t.platform='quotex' OR json_extract(t.extra_json,'$.fees_complete') THEN t.pnl END net,
                   t.result
            FROM trades t LEFT JOIN decisions d ON t.decision_id=d.id
            WHERE unixepoch(t.ts)>=? AND unixepoch(t.ts)<? AND t.result IN ('win','loss','flat')
              AND coalesce(json_extract(t.extra_json,'$.dry_run'),0)=0
        """, (since, cutoff)).fetchall()
    days = defaultdict(set)
    for row in seen_days:
        days[row["platform"]].add(row["day"])
    by_arm = defaultdict(list)
    for row in rows:
        if row["closed"] is None or row["closed"] >= cutoff:
            days[row["platform"]].discard(datetime.fromtimestamp(row["opened"], timezone.utc).date().isoformat())
            continue
        by_arm[row["platform"], row["arm"]].append(row)

    def measure(platform, arm):
        fills = []
        totals = dict.fromkeys(days[platform], 0.0)
        split = defaultdict(list)
        gaps = 0
        for row in by_arm[platform, arm]:
            day = datetime.fromtimestamp(row["opened"], timezone.utc).date().isoformat()
            if day not in totals:
                continue
            pnl = row["pnl"]
            if pnl is None:
                gaps += 1
                continue
            totals[day] += pnl
            if row["result"] == "skipped":
                continue
            fills.append(pnl)
            payout = row["payout"]
            bracket = "80%+" if payout is not None and payout >= 80 else "65–79%" if payout is not None else "spot"
            split[row["asset"], row["side"], bracket].append(pnl)
        equity = peak = dd = 0.0
        for pnl in fills:
            equity += pnl
            peak = max(peak, equity)
            dd = max(dd, peak - equity)
        return fills, totals, dd, gaps, split

    candidates = {"binance": ("v2_cost", "v2_cost_rebound", "v2_reversal"),
                  "quotex": ("v2_payout80", "v2_reversal")}
    comparisons = []
    strata = []
    for platform, arms in candidates.items():
        baseline, baseline_days, baseline_dd, _, _ = measure(platform, "v2_baseline")
        for arm in ("v2_baseline", *arms):
            fills, totals, dd, gaps, split = measure(platform, arm)
            for tags, pnls in sorted(split.items()):
                strata.append((platform, arm, *tags, len(pnls), sum(pnls)))
            sample = [totals[day] - baseline_days[day] for day in sorted(totals)]
            lower = None
            enough = len(sample) >= 10 and min(len(baseline), len(fills)) >= 100
            if arm != "v2_baseline" and enough:
                rng = random.Random(20261205)
                effects = sorted(mean(rng.choices(sample, k=len(sample))) for _ in range(5000))
                lower = effects[125]
            net = sum(fills)
            comparisons.append(dict(platform=platform, arm=arm, trades=len(fills), sessions=len(sample),
                                    net=net, mean_trade=mean(fills) if fills else None,
                                    mean_session=mean(totals.values()) if totals else None,
                                    wins=sum(p > 0 for p in fills), losses=sum(p < 0 for p in fills),
                                    profitable_sessions=sum(p > 0 for p in totals.values()),
                                    drawdown=dd, gaps=gaps, lower95=lower,
                                    passes=lower is not None and lower > 0 and net > 0 and dd <= baseline_dd))

    paired = defaultdict(dict)
    for row in rows:
        if row["arm"] in {"v2_llm_rules", "v2_llm_model"}:
            paired[row["platform"], row["setup_key"]][row["arm"]] = row
    review = defaultdict(list)
    for (platform, _), pair in paired.items():
        rule, model = pair.get("v2_llm_rules"), pair.get("v2_llm_model")
        if rule and model and all(r["pnl"] is not None and r["closed"] < cutoff for r in (rule, model)):
            review[platform].append((rule["pnl"], model["pnl"], model["result"] == "skipped"))
    audits = defaultdict(list)
    for r in execution:
        bracket = ("spot" if r["platform"] == "binance" else "unknown" if r["payout"] is None else
                   "80%+" if r["payout"] >= 80 else "65–79%" if r["payout"] >= 65 else "<65%")
        audits[r["platform"], r["asset"], r["direction"], bracket].append(r["net"])
    return comparisons, strata, dict(review), sorted(audits.items())


def print_validation(path, since):
    comparisons, strata, review, audits = validation(path, since, datetime.now(timezone.utc))
    print("Forward validation (completed UTC sessions)")
    def money(value):
        return "—" if value is None else f"{value:.4f}"
    for r in comparisons:
        decisive = r["wins"] + r["losses"]
        accuracy = f"{r['wins'] / decisive:.1%}" if decisive else "—"
        print(f"{r['platform']:7} {r['arm']:18} trades={r['trades']} sessions={r['sessions']} "
              f"win_rate={accuracy} profitable={r['profitable_sessions']}/{r['sessions']} net={money(r['net'])} "
              f"mean/trade={money(r['mean_trade'])} mean/session={money(r['mean_session'])} "
              f"DD={money(r['drawdown'])} gaps={r['gaps']} lower95={money(r['lower95'])}"
              f"{' meets demo gate' if r['passes'] else ''}")
    for platform, arm, asset, side, payout, n, pnl in strata:
        print(f"Paper {platform} {arm} {asset} {side} {payout} closed={n} net={money(pnl)}")
    for platform, matches in sorted(review.items()):
        print(f"LLM {platform} paired={len(matches)} skips={sum(skipped for _, _, skipped in matches)} "
              f"rules={money(sum(a for a, _, _ in matches))} model={money(sum(b for _, b, _ in matches))}")
    for (platform, asset, side, bracket), pnls in audits:
        observed = [p for p in pnls if p is not None]
        print(f"Demo {platform} {asset} {side} {bracket} closed={len(pnls)} "
              f"unknown_net={len(pnls) - len(observed)} verified_net={money(sum(observed))}")
    if not comparisons:
        print("No v2 strategy opportunities recorded yet.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=date.fromisoformat, default=date.min, help="First UTC entry date (YYYY-MM-DD)")
    parser.add_argument("--validation", action="store_true", help="Show frozen v2 promotion checks and paired reviews")
    args = parser.parse_args()
    path = Path(__file__).resolve().parents[1] / "logs" / "ledger.db"
    since = datetime.combine(args.since, time.min, timezone.utc).timestamp()
    if args.validation and path.exists():
        print_validation(path, since)
        raise SystemExit(0)
    rows = report(path, since) if path.exists() else []
    if rows:
        print("UTC day     Desk     Paper strategy   Closed  Win Loss       P/L     Mean   Max DD  Open  Gaps")
        for day, desk, arm, n, wins, losses, pnl, avg, dd, opened, gaps in rows:
            mean = f"{avg:.4f}" if avg is not None else "—"
            print(f"{day}  {desk:7}  {arm:16} {n:4} {wins:4} {losses:4} {pnl:9.4f} {mean:>8} {dd:8.4f} {opened:5} {gaps:5}")
        print("Veto P/L is what skipped setups would have earned. Spot includes simulated fees and slippage; API spend is separate.")
    else:
        print("No forward paper entries in this period.")
