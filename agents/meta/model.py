"""Offline model fitting and small JSON runtime artifacts."""
import json
import math
from pathlib import Path

import numpy as np
from sklearn.calibration import calibration_curve
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from agents.meta.features import NUMERIC, VERSION


def fit_logistic(train, calibration, columns=NUMERIC, *, target="win"):
    features = list(columns)
    transform = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler())
    x_train = transform.fit_transform(train[features])
    model = LogisticRegression(C=0.25, max_iter=1000).fit(x_train, train[target])
    x_cal = transform.transform(calibration[features])
    raw_cal = model.decision_function(x_cal)
    platt = LogisticRegression(C=1.0).fit(raw_cal.reshape(-1, 1), calibration[target])
    artifact = {
        "feature_version": VERSION, "features": features,
        "impute": transform.steps[0][1].statistics_.tolist(),
        "mean": transform.steps[1][1].mean_.tolist(),
        "scale": transform.steps[1][1].scale_.tolist(),
        "coef": (platt.coef_[0, 0] * model.coef_[0]).tolist(),
        "intercept": float(platt.coef_[0, 0] * model.intercept_[0] + platt.intercept_[0]),
    }
    return artifact


def score_frame(artifact, frame):
    x = frame[artifact["features"]].to_numpy(dtype=float)
    filled = np.where(np.isfinite(x), x, artifact["impute"])
    z = (filled - artifact["mean"]) / artifact["scale"] @ artifact["coef"] + artifact["intercept"]
    return 1 / (1 + np.exp(-np.clip(z, -50, 50)))


def score_one(artifact, values):
    z = artifact["intercept"]
    for name, impute, mean, scale, coef in zip(
        artifact["features"], artifact["impute"], artifact["mean"], artifact["scale"], artifact["coef"]
    ):
        value = values.get(name)
        value = value if value is not None and math.isfinite(value) else impute
        z += coef * (value - mean) / scale
    return 1 / (1 + math.exp(-max(-50.0, min(50.0, z))))


def fit_boosted(train, calibration, test):
    features = [name for name in NUMERIC if train[name].nunique(dropna=True) > 1]
    if not features:
        return np.full(len(test), calibration.win.mean())
    model = HistGradientBoostingClassifier(max_iter=70, max_depth=2, max_leaf_nodes=4,
                                           l2_regularization=10, min_samples_leaf=25,
                                           early_stopping=False, random_state=42)
    model.fit(train[features], train.win)
    raw_cal = model.decision_function(calibration[features]).reshape(-1, 1)
    platt = LogisticRegression(C=1.0).fit(raw_cal, calibration.win)
    return platt.predict_proba(model.decision_function(test[features]).reshape(-1, 1))[:, 1]


def metrics(y, p):
    return {
        "auc": roc_auc_score(y, p) if len(set(y)) == 2 else None,
        "brier": brier_score_loss(y, p),
        "log_loss": log_loss(y, p, labels=[0, 1]),
    }


def save_curve(path, y, p):
    from matplotlib.figure import Figure

    figure = Figure(figsize=(5, 4), layout="constrained")
    ax = figure.subplots()
    observed, predicted = calibration_curve(y, p, n_bins=8, strategy="quantile")
    ax.plot([0, 1], [0, 1], color="gray", linestyle="--")
    ax.plot(predicted, observed, marker="o")
    ax.set(xlim=(0, 1), ylim=(0, 1), xlabel="Predicted P(win)", ylabel="Observed win fraction",
           title="Walk-forward calibration")
    figure.savefig(path, dpi=160)


def save_artifact(path, artifact):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(artifact, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)
