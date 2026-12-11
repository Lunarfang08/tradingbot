"""Train and report separately for each platform using purged forward folds."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from agents.meta.evaluation import bootstrap_daily, dataset, returns_summary, select_policy, walk_forward
from agents.meta.model import fit_boosted, fit_logistic, metrics, save_artifact, save_curve, score_frame
from shared.config_loader import load_yaml
from shared.ledger import DEFAULT_DB


def allowed(frame, probability, threshold, platform):
    floor = threshold if platform == "binance" else np.maximum(threshold, 1 / (1 + frame.payout / 100))
    return np.asarray(probability >= floor)


def metric_text(value):
    return f"{value:.4f}" if value is not None else "—"


def interval_text(value):
    return f"[{value[0]:.4f}, {value[1]:.4f}]" if value is not None else "insufficient blocks"


def summary_row(name, ts, returns):
    summary = returns_summary(ts, returns)
    rate = summary["wins"] / summary["n"] if summary["n"] else None
    return (f"| {name} | {summary['n']} | {metric_text(rate)} | {interval_text(summary['win_ci'])} "
            f"| {metric_text(summary['mean'])} | {interval_text(summary['ci'])} "
            f"| {summary['total']:.4f} | {metric_text(summary['pf'])} |")


def train_platform(data, platform, horizon, threshold, output, folds=4):
    lines = [f"## {platform.title()}", "",
             f"Usable hypothetical labels {len(data)}. Label purge {horizon:g}s. "
             f"Predeclared minimum P(win) {threshold:.2f}.", ""]
    rng = np.random.default_rng(155)
    parts = []
    artifact = None
    for fold in walk_forward(data, horizon, folds):
        if len(fold.train) < 30 or len(fold.calibration) < 15 or any(
            part.win.nunique() < 2 for part in (fold.train, fold.calibration)
        ):
            continue
        artifact = fit_logistic(fold.train, fold.calibration)
        test = fold.test.assign(logistic=score_frame(artifact, fold.test),
                                boosted=fit_boosted(fold.train, fold.calibration, fold.test))
        shuffled = fit_logistic(fold.train.assign(win=rng.permutation(fold.train.win)),
                                fold.calibration.assign(win=rng.permutation(fold.calibration.win)))
        test["shuffled"] = score_frame(shuffled, test)
        test["fold"] = len(parts) + 1
        for model in ("logistic", "boosted", "shuffled"):
            m = metrics(test.win, test[model])
            lines.append(f"- Fold {len(parts)+1} {model}, n={len(test)}, AUC {metric_text(m['auc'])}, "
                         f"Brier {m['brier']:.4f}, log loss {m['log_loss']:.4f}.")
        parts.append(test)
    if not parts:
        return lines + ["**Do not deploy.** Insufficient purged training, calibration, and test data.", ""], None

    scored = pd.concat(parts, ignore_index=True)
    lines += [""]
    for model in ("logistic", "boosted", "shuffled"):
        m = metrics(scored.win, scored[model])
        lines.append(f"- Aggregate {model}, n={len(scored)}, AUC {metric_text(m['auc'])}, "
                     f"Brier {m['brier']:.4f}, log loss {m['log_loss']:.4f}.")
    save_curve(output / f"calibration_{platform}.png", scored.win, scored.logistic)
    lines += ["", f"[Logistic calibration curve](calibration_{platform}.png)", ""]
    if platform == "quotex":
        lines += ["Quotex applies the payout-specific break-even floor `1 / (1 + payout_fraction)`.", ""]
    lines += ["| Hypothetical policy | Trades | Win fraction | Wilson 95% | Net per unit staked | Day-block 95% "
              "| Total normalized P/L | Profit factor |",
              "| --- | ---: | ---: | --- | ---: | --- | ---: | ---: |"]
    baseline = select_policy(scored, np.ones(len(scored), bool), platform)
    chosen = select_policy(scored, allowed(scored, scored.logistic, threshold, platform), platform)
    null = select_policy(scored, allowed(scored, scored.shuffled, threshold, platform), platform)
    boosted = select_policy(scored, allowed(scored, scored.boosted, threshold, platform), platform)
    for title, mask in (("Ungated", baseline), ("Logistic at declared floor", chosen),
                        ("Boosted at declared floor", boosted), ("Shuffled-label control", null)):
        lines.append(summary_row(title, scored.ts[mask], scored.net_return[mask]))
    if platform == "quotex":
        payout = scored.payout.fillna(0).to_numpy() / 100
        original = scored.net_return.to_numpy()
        opposite = np.where(original > 0, -1, np.where(original < 0, payout, 0))
        random_results = np.where(rng.integers(2, size=len(scored)) == 0, original, opposite)
        lines.append(summary_row("Random direction, same entries", scored.ts[baseline], random_results[baseline]))
    else:
        random_gate = rng.random(len(scored)) < chosen.sum() / max(1, baseline.sum())
        random_mask = select_policy(scored, random_gate, platform)
        lines.append(summary_row("Random entry filter (Spot long-only)", scored.ts[random_mask], scored.net_return[random_mask]))
    for level in sorted({0.50, 0.55, 0.60, 0.65, 0.70, 0.75} - {threshold}):
        take = select_policy(scored, allowed(scored, scored.logistic, level, platform), platform)
        lines.append(summary_row(f"Logistic diagnostic floor {level:.2f}", scored.ts[take], scored.net_return[take]))
    lines += ["", "### Fold expectancy at the declared threshold", "",
              "| Fold | Ungated trades | Ungated mean | Gated trades | Gated mean |",
              "| ---: | ---: | ---: | ---: | ---: |"]
    for fold in scored.fold.unique():
        base_rows = (scored.fold == fold) & baseline
        gate_rows = (scored.fold == fold) & chosen
        lines.append(f"| {fold} | {base_rows.sum()} | {metric_text(scored.net_return[base_rows].mean() if base_rows.any() else None)} "
                     f"| {gate_rows.sum()} | {metric_text(scored.net_return[gate_rows].mean() if gate_rows.any() else None)} |")
    values = scored.net_return.to_numpy()
    paired = np.where(chosen, values, 0) - np.where(baseline, values, 0)
    eligible = scored.eligible.astype(bool).to_numpy() & ~scored.cost_blocked.astype(bool).to_numpy()
    paired_ci = bootstrap_daily(scored.ts[eligible], paired[eligible])
    selected = returns_summary(scored.ts[chosen], values[chosen])
    regimes = set(scored.loc[chosen, "regime"].dropna()) - {"unknown"}
    control_beaten = values[chosen].sum() > values[null].sum()
    approved = bool(chosen.sum() >= 300 and len(regimes) >= 2 and len(parts) == folds
                    and selected["ci"] and selected["ci"][0] > 0 and paired_ci and paired_ci[0] > 0
                    and control_beaten)
    lines += ["", f"Paired improvement 95% interval per eligible opportunity {interval_text(paired_ci)}. "
              f"Selected regimes {', '.join(sorted(regimes)) or 'none'}.",
              "", "**Deploy to demo gate after shadow review.**" if approved else "**Do not deploy.**"]
    if not control_beaten:
        lines.append("No edge found against the shuffled-label control.")
    if chosen.sum() < 300:
        lines.append(f"Insufficient selected out-of-sample trades ({chosen.sum()} of 300 required).")
    lines.append("The policy comparison uses the recorded pre-gate eligible opportunities and models inventory and daily "
                 "loss limits within that stream. A blocked order can change future eligibility in the real desk.")
    importance = sorted(zip(artifact["features"], artifact["coef"]), key=lambda item: -abs(item[1]))
    lines += ["", "Largest calibrated standardized coefficients from the last fold. Correlated inputs and regularization "
              "limit interpretation, and coefficients do not imply causation.",
              "", *(f"- `{name}` {coef:.4f}" for name, coef in importance[:10]), ""]
    artifact.update(platform=platform, approved=approved, threshold=float(threshold),
                    validated_through=float(scored.end_at.max()))
    artifact["model_id"] = sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest()[:16]
    return lines, artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output", type=Path, default=Path("reports"))
    parser.add_argument("--platform", choices=("quotex", "binance", "all"), default="all")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cfg = load_yaml("config/agents.yaml")
    lines = ["# Meta-model walk-forward evaluation", "",
             "All results below are hypothetical. The policy floor is fixed before evaluating test folds. "
             "Confidence intervals resample UTC days and require at least five days.", ""]
    with threadpool_limits(limits=1):
        for platform in ("quotex", "binance") if args.platform == "all" else (args.platform,):
            settings = cfg["platforms"][platform]
            horizon = (int(settings["expiry"].removesuffix("m")) if platform == "quotex" else settings["hold_minutes"]) * 60
            minimum = float(cfg["meta_gate"]["min_p_win"][platform])
            result, artifact = train_platform(dataset(args.db, platform), platform, horizon, minimum, args.output)
            lines.extend(result)
            if artifact:
                save_artifact(args.output / f"meta_{platform}.json", artifact)
            else:
                # Replace an earlier approval if this run cannot substantiate it.
                save_artifact(args.output / f"meta_{platform}.json", {"platform": platform, "approved": False})
    path = args.output / f"meta_model_{datetime.now(timezone.utc):%Y-%m-%d}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
