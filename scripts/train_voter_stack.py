"""Fit an offline SignalCouncil stacker and write a review-only weights file."""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import log_loss
import yaml

from agents.meta.evaluation import HORIZONS, read_frame, walk_forward
from agents.meta.model import fit_logistic, score_frame
from shared.config_loader import load_yaml
from shared.ledger import DEFAULT_DB


def voter_dataset(path, platform):
    rows = read_frame(path, """
        SELECT t.id,t.direction,t.pnl,d.ts,d.confidence AS council_confidence,
               json_extract(t.extra_json,'$.settled_at') AS end_at,
               v.agent,v.side,v.confidence
        FROM trades t JOIN decisions d ON d.id=t.decision_id
        JOIN agent_votes v ON v.decision_id=d.id
        LEFT JOIN settlement_receipts r ON r.trade_key=t.idempotency_key
        WHERE t.platform=? AND t.result IN ('win','loss','flat')
          AND json_extract(t.extra_json,'$.settled_at') IS NOT NULL
          AND NOT COALESCE(json_extract(t.extra_json,'$.dry_run'),0)
          AND (r.trade_key IS NOT NULL OR json_extract(t.extra_json,'$.fees_complete')=1)
        ORDER BY d.ts,t.id,v.id
    """, (platform,), tables=("trades", "decisions", "agent_votes", "settlement_receipts"))
    if rows.empty:
        return rows
    rows["ts"] = pd.to_datetime(rows.ts, utc=True, errors="coerce", format="mixed").map(
        lambda value: value.timestamp() if pd.notna(value) else np.nan)
    rows = rows[(rows.end_at > rows.ts) & rows.confidence.between(0, 1)]
    if rows.empty:
        return rows
    aligned = rows.side.map({"BUY": 1, "CALL": 1, "PUT": -1, "SELL": -1, "FLAT": 0})
    decision = rows.direction.map({"BUY": 1, "CALL": 1, "PUT": -1, "SELL": -1})
    rows["vote"] = aligned.fillna(0) * decision.fillna(0) * rows.confidence
    votes = rows.pivot_table(index="id", columns="agent", values="vote", aggfunc="last", fill_value=0)
    base = rows.drop_duplicates("id").set_index("id")[["ts", "end_at", "council_confidence", "pnl"]]
    base["win"] = (base.pnl > 0).astype(int)
    return base.join(votes).sort_values("ts", kind="stable")


def stack(data, platform, weights):
    metadata = {"ts", "end_at", "council_confidence", "pnl", "win"}
    voters = list(sorted(set(data.columns) - metadata))
    actual, full, simple = [], [], []
    ablated = {voter: [] for voter in voters}
    artifact = None
    if not voters:
        return None
    vector = np.array([weights.get(voter, 0) for voter in voters])
    for fold in walk_forward(data, HORIZONS[platform]):
        if len(fold.train) < 30 or len(fold.calibration) < 15 or any(
            part.win.nunique() < 2 for part in (fold.train, fold.calibration)
        ):
            continue
        artifact = fit_logistic(fold.train, fold.calibration, voters)
        for part in (fold.train, fold.calibration, fold.test):
            weighted = part[voters].to_numpy() @ vector
            if part is fold.train:
                train = part.assign(hand_weights=weighted)
            elif part is fold.calibration:
                cal = part.assign(hand_weights=weighted)
            else:
                test = part.assign(hand_weights=weighted)
        hand = fit_logistic(train, cal, ("hand_weights",))
        full.extend(score_frame(artifact, test))
        simple.extend(score_frame(hand, test))
        actual.extend(test.win)
        for voter in voters:
            remaining = [name for name in voters if name != voter]
            if remaining:
                less = fit_logistic(train, cal, remaining)
                ablated[voter].extend(score_frame(less, test))
    if artifact is None:
        return None
    full_loss = float(log_loss(actual, full, labels=[0, 1]))
    simple_loss = float(log_loss(actual, simple, labels=[0, 1]))
    coefficients = {name: float(coef / scale) for name, coef, scale in
                    zip(voters, artifact["coef"], artifact["scale"])}
    positives = sum(max(0, c) for c in coefficients.values())
    proposal = {name: float(max(0, coef) / positives) for name, coef in coefficients.items()} if positives else {}
    contribution = {name: float(log_loss(actual, scored, labels=[0, 1]) - full_loss)
                    for name, scored in ablated.items() if scored}
    return {"out_of_sample": len(actual), "stacker_log_loss": full_loss, "hand_weight_log_loss": simple_loss,
            "coefficients": coefficients, "ablation_log_loss_increase": contribution,
            "recommended_voters": proposal if full_loss < simple_loss else {}, "stacker": artifact}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output", type=Path, default=Path("reports/recommended_voter_weights.yaml"))
    args = parser.parse_args()
    weights = load_yaml("config/weights.yaml").get("voters", {})
    by_platform = {}
    for platform in HORIZONS:
        measured = stack(voter_dataset(args.db, platform), platform, weights)
        by_platform[platform] = measured or {"status": "insufficient purged broker-settled data"}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(yaml.safe_dump({"online_enabled": False, "platforms": by_platform}, sort_keys=False),
                           encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
