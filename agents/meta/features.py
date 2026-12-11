"""Features from observations that were available at the candidate timestamp."""
from datetime import datetime, timezone
import math

import numpy as np
import pandas as pd

from shared.indicators import bollinger, ema, rsi

VERSION = 1
NUMERIC = (
    "move_bps", "move_15_bps", "move_30_bps", "threshold_bps", "realized_volatility",
    "atr_bps", "tick_count", "staleness_s", "spread_bps", "book_5", "book_10",
    "microprice_bps", "taker_imbalance", "cost_bps", "expected_move_bps", "payout",
    "hour", "weekday", "session", "rsi", "ema_distance_bps", "bollinger_position",
    "adx", "atr_percentile", "loss_streak", "win_rate_20", "is_put",
)


def snapshot(quotes, ts, price, *, sentinel, asset, prior, inputs):
    known = [q for q in quotes if q[0] <= ts]
    now = datetime.fromtimestamp(ts, timezone.utc)
    features = {**inputs, "hour": now.hour, "weekday": now.weekday(),
                "session": int(now.hour in (sentinel.session_cfg.get("allowed_hours_utc") or range(24)))}
    features["quote_samples"] = sum(q[0] > ts - 60 for q in known)
    features.setdefault("tick_count", features["quote_samples"])
    for seconds in (15, 30):
        anchor = next((q[1] for q in reversed(known) if q[0] <= ts - seconds), None)
        features[f"move_{seconds}_bps"] = 10000 * (price / anchor - 1) if anchor else None
    bars = [(q[0], q[1]) for q in known if int(q[0] // 60) < int(ts // 60)]
    if bars:
        frame = pd.DataFrame(bars, columns=["ts", "price"])
        frame = frame.groupby(frame.ts // 60)["price"].agg(open="first", high="max", low="min", close="last")
        # Use the contiguous suffix of completed minutes.
        gaps = np.flatnonzero(np.diff(frame.index) != 1)
        frame = frame.iloc[gaps[-1] + 1:] if len(gaps) else frame
        if len(frame) >= 20 and frame.index[-1] == int(ts // 60) - 1:
            market = sentinel.evaluate(asset, frame)
            close = frame.close
            lower, _, upper = bollinger(close)
            width = upper.iloc[-1] - lower.iloc[-1]
            features.update(
                realized_volatility=float(np.sqrt((np.log(close).diff().tail(15).dropna() ** 2).sum())),
                atr_bps=10000 * market.atr / close.iloc[-1],
                regime=market.regime.value, adx=market.adx, atr_percentile=market.atr_percentile,
                rsi=rsi(close).iloc[-1], ema_distance_bps=10000 * (price / ema(close, 21).iloc[-1] - 1),
                bollinger_position=(price - lower.iloc[-1]) / width if width else None,
            )
    if prior:
        streak = next((i for i, win in enumerate(prior) if win), len(prior))
        features.update(loss_streak=streak, win_rate_20=sum(prior) / len(prior))
    return {k: (None if isinstance(v, (float, np.floating)) and not math.isfinite(v) else v)
            for k, v in features.items()}
