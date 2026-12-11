"""Audit review groups and test a post-review regime tag offline."""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import log_loss

from agents.meta.evaluation import HORIZONS, bootstrap_daily, dataset, read_frame, walk_forward
from agents.meta.features import NUMERIC
from agents.meta.model import fit_logistic, score_frame
from scripts.train_meta_model import interval_text, summary_row
from shared.ledger import DEFAULT_DB


def tag_test(data, post, platform):
    if post.empty:
        return None
    tagged = data.drop(columns=["end_at", "win", "net_return"]).merge(post, on="id")
    tagged = tagged[tagged.entry_at > tagged.review_at].copy()
    if tagged.empty:
        return None
    tagged["ts"] = tagged.entry_at
    tagged["win"] = (tagged.post_return > 0).astype(int)
    columns = [f"tag_{tag}" for tag in ("trend", "range", "chaos", "unknown")]
    for name in columns:
        tagged[name] = (tagged.llm_regime == name[4:]).astype(int)
    differences, ts = [], []
    for fold in walk_forward(tagged, HORIZONS[platform]):
        if len(fold.train) < 30 or len(fold.calibration) < 15 or any(
            part.win.nunique() < 2 for part in (fold.train, fold.calibration)
        ):
            continue
        base = fit_logistic(fold.train, fold.calibration)
        add_tag = fit_logistic(fold.train, fold.calibration, (*NUMERIC, *columns))
        base_p = score_frame(base, fold.test)
        tag_p = score_frame(add_tag, fold.test)
        for y, p, q in zip(fold.test.win, base_p, tag_p):
            differences.append(log_loss([y], [p], labels=[0, 1]) - log_loss([y], [q], labels=[0, 1]))
        ts.extend(fold.test.ts)
    if not differences:
        return None
    return len(differences), float(np.mean(differences)), bootstrap_daily(ts, differences)


def approval_gap(compared, veto):
    daily = compared.assign(day=(compared.ts // 86400).astype(int), veto=veto).groupby(
        ["day", "veto"]
    ).net_return.agg(["sum", "count"]).unstack().fillna(0)
    if set(daily["count"].columns) != {False, True} or (daily["count"] > 0).sum().min() < 5:
        return None
    blocks = daily.to_numpy()
    sampled = blocks[np.random.default_rng(157).integers(len(blocks), size=(2000, len(blocks)))].sum(axis=1)
    sampled = sampled[(sampled[:, 2:] > 0).all(axis=1)]
    if not len(sampled):
        return None
    difference = sampled[:, 0] / sampled[:, 2] - sampled[:, 1] / sampled[:, 3]
    return tuple(np.quantile(difference, (.025, .975)))


def report(path):
    lines = ["# LLM veto audit", "",
             "All results are hypothetical. Fresh reviews are separated from cached reviews. "
             "Review availability and cooldowns affect which setups are reviewed, so groups are observational.", ""]
    post = read_frame(path, """
        SELECT candidate_id AS id,entry_at,end_at,pnl/stake AS post_return
        FROM candidate_review_labels
        WHERE label_source='hypothetical' AND pnl IS NOT NULL AND stake>0 AND end_at>entry_at
    """, tables=("candidate_review_labels",))
    for platform in HORIZONS:
        data = dataset(path, platform)
        lines += [f"## {platform.title()}", ""]
        if data.empty:
            lines += ["Insufficient candidate labels to audit the veto.", ""]
            continue
        data = data[~data.review_reused.astype(bool)].copy()
        groups = {"Binding veto": data.review == "veto", "Advisory veto": data.review == "advisory_veto",
                  "Approved": data.review == "accepted",
                  "Unreviewed / abstained": ~data.review.isin(("accepted", "veto", "advisory_veto"))}
        lines += ["| Review | Trades | Win fraction | Wilson 95% | Expectancy | Day-block 95% | Total normalized P/L | PF |",
                  "| --- | ---: | ---: | --- | ---: | --- | ---: | ---: |"]
        for group, mask in groups.items():
            lines.append(summary_row(group, data.ts[mask], data.net_return[mask]))
        compared = data[data.review.isin(("veto", "advisory_veto", "accepted"))].copy()
        if compared.empty:
            lines += ["", "Insufficient matched review-policy outcomes.", ""]
        else:
            is_veto = compared.review.isin(("veto", "advisory_veto"))
            # For each reviewed setup compare taking the rule signal with taking it only after approval.
            delta = np.where(is_veto, -compared.net_return, 0)
            ci = bootstrap_daily(compared.ts, delta)
            gap = approval_gap(compared, is_veto)
            verdict = ("Vetoes improved paired expectancy and vetoed trades performed worse." if ci and ci[0] > 0 and gap and gap[0] > 0 else
                       "The audit does not establish veto value. Evaluate the review as a feature "
                       "or remove it from the decision path after a forward test.")
            lines += ["", f"Paired improvement per review {delta.mean():.4f}, 95% {interval_text(ci)}. "
                      f"Approved minus vetoed expectancy 95% {interval_text(gap)}. {verdict}", ""]
        tag = tag_test(data, post, platform)
        if tag:
            n, gain, ci = tag
            lines += [f"Post-review tag log-loss improvement {gain:.4f} over {n} forward rows, "
                      f"95% {interval_text(ci)}. "
                      + ("Retain for research." if ci and ci[0] > 0 else "Keep the tag out of the model."), ""]
        else:
            lines += ["Insufficient post-review labels to evaluate the regime tag.", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output", type=Path, default=Path("reports/llm_veto_audit.md"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report(args.db), encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
