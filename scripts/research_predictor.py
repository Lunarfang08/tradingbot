#!/usr/bin/env python3
"""Walk-forward test of a 1-minute direction predictor built on past+present multi-timeframe trend features.
Train on trailing TRAIN_DAYS, test on next TEST_DAYS, roll. Accuracy by confidence band, Wilson CI. No look-ahead."""
import sys, math, numpy as np, pandas as pd
sys.path.insert(0, ".")
from sklearn.ensemble import HistGradientBoostingClassifier
from shared.trend_features import build
TRAIN_DAYS, TEST_DAYS = 90, 30
def wilson(w, n, z=1.96):
    p = w/n; d = 1+z*z/n; c = p+z*z/(2*n); m = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)); return 100*(c-m)/d, 100*(c+m)/d
def run(name, path):
    df = pd.read_csv(path, parse_dates=[0]); df = df.set_index(df.columns[0]).sort_index()
    df.index = pd.to_datetime(df.index, utc=True)
    X = build(df); y = (df.close.shift(-1) > df.close).astype(float); tie = df.close.shift(-1) == df.close
    ok = X.notna().all(axis=1) & ~tie & y.notna(); X, y = X[ok], y[ok]
    t0, t_end = X.index[0], X.index[-1]; start = t0 + pd.Timedelta(days=TRAIN_DAYS); P, Y = [], []
    while start + pd.Timedelta(days=TEST_DAYS) <= t_end:
        tr = X.index < start; tr &= X.index >= start - pd.Timedelta(days=TRAIN_DAYS)
        te = (X.index >= start) & (X.index < start + pd.Timedelta(days=TEST_DAYS))
        # purge: drop the last 5 training rows next to the test window
        m = HistGradientBoostingClassifier(max_depth=4, learning_rate=0.05, max_iter=150, l2_regularization=1.0, random_state=0)
        m.fit(X[tr].iloc[:-5], y[tr].iloc[:-5]); P.append(pd.Series(m.predict_proba(X[te])[:, 1], index=X.index[te])); Y.append(y[te])
        start += pd.Timedelta(days=TEST_DAYS)
    p = pd.concat(P); yy = pd.concat(Y).loc[p.index]; conf = (p-0.5).abs()
    print(f"\n{name}: out-of-sample bars={len(p)} folds={len(P)}  overall acc={100*((p>0.5)==(yy>0.5)).mean():.2f}%")
    for q in (0, 0.5, 0.8, 0.9, 0.95, 0.99):
        thr = conf.quantile(q); sel = conf >= thr; n = int(sel.sum()); w = int(((p[sel] > 0.5) == (yy[sel] > 0.5)).sum()); lo, hi = wilson(w, n)
        print(f"  top {100*(1-q):5.1f}% confident (|p-.5|>={thr:.3f}) n={n:7d} acc={100*w/n:.2f}% CI[{lo:.2f},{hi:.2f}]")
for nm, pth in (("BTCUSDT", "data/binance_1m/btcusdt_1m.csv"), ("ETHUSDT", "data/binance_1m/ethusdt_1m.csv"), ("EURUSDT", "data/binance_1m/eurusdt_1m.csv")):
    run(nm, pth)
