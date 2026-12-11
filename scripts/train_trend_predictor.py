#!/usr/bin/env python3
"""Train the trend predictor on the most recent real BTC+ETH 1m data and save data/models/trend_predictor.joblib."""
import sys, datetime as dt, numpy as np, pandas as pd, joblib
sys.path.insert(0, ".")
from sklearn.ensemble import HistGradientBoostingClassifier
from shared.trend_features import build
def prep(path, n):
    df = pd.read_csv(path, parse_dates=[0]); df = df.set_index(df.columns[0]).sort_index(); df.index = pd.to_datetime(df.index, utc=True)
    X = build(df); y = (df.close.shift(-1) > df.close).astype(float); tie = df.close.shift(-1) == df.close
    ok = X.notna().all(axis=1) & ~tie & y.notna(); return X[ok].iloc[-n:], y[ok].iloc[-n:]
parts = [prep("data/binance_1m/btcusdt_1m.csv", 300000), prep("data/binance_1m/ethusdt_1m.csv", 300000)]
X = pd.concat([p[0] for p in parts]); y = pd.concat([p[1] for p in parts])
m = HistGradientBoostingClassifier(max_depth=4, learning_rate=0.05, max_iter=150, l2_regularization=1.0, random_state=0).fit(X, y)
joblib.dump({"model": m, "features": list(X.columns), "trained_at": dt.datetime.utcnow().isoformat(), "rows": len(X)}, "data/models/trend_predictor.joblib")
print("saved model rows=", len(X), "features=", len(X.columns))
