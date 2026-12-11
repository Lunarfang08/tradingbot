"""Trend Predictor - estimates P(next 1m candle closes UP) from the PAST and PRESENT multi-timeframe trend.

Features: shared/trend_features.py (returns over 1..180 min, distance to EMAs, EMA slopes, RSI, Bollinger/range
position, candle body, streaks, cross-horizon trend agreement). Model: gradient boosting trained walk-forward-validated
on real BTC/ETH 1m data (scripts/train_trend_predictor.py). The model only ever speaks when |p-0.5| >= min_edge.
Every prediction is appended to logs/predictor_shadow.jsonl so live accuracy can be audited
(scripts/predictor_report.py) - the live record, not the backtest, decides whether it stays on.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import pandas as pd

from shared.trend_features import MAX_LOOKBACK, build

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = ROOT / "data" / "models" / "trend_predictor.joblib"
SHADOW_LOG = ROOT / "logs" / "predictor_shadow.jsonl"


class TrendPredictor:
    def __init__(self, cfg: dict[str, Any] | None = None, *, model_path: Path | None = None, shadow_log: Path | None = None):
        cfg = cfg or {}
        self.min_edge = float(cfg.get("min_edge", 0.05))
        self.shadow_log = shadow_log or SHADOW_LOG
        self.model = None
        self.features: list[str] = []
        self._last_bar: dict[str, Any] = {}
        path = model_path or Path(cfg.get("model_path") or DEFAULT_MODEL)
        try:
            import joblib

            blob = joblib.load(path)
            self.model, self.features = blob["model"], list(blob["features"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("TrendPredictor model not loaded (%s) - voter stays FLAT", exc)

    @property
    def ready(self) -> bool:
        return self.model is not None

    def predict(self, closed: pd.DataFrame, asset: str = "") -> float | None:
        """P(up) for the bar AFTER the last closed bar, or None if not enough history / no model."""
        if self.model is None or closed is None or len(closed) < MAX_LOOKBACK:
            return None
        try:
            window = closed.iloc[-(MAX_LOOKBACK + 60):]
            x = build(window).iloc[[-1]][self.features]
            if x.isna().any(axis=None):
                return None
            p = float(self.model.predict_proba(x)[0, 1])
        except Exception as exc:  # noqa: BLE001
            logger.debug("TrendPredictor predict failed: %s", exc)
            return None
        self._shadow(asset, closed.index[-1], p, float(closed["close"].iloc[-1]))
        return p

    def _shadow(self, asset: str, bar_time, p: float, last_close: float) -> None:
        """Append one record per (asset, closed bar). Outcome is joined later from the candle archive."""
        if self._last_bar.get(asset) == bar_time:
            return
        self._last_bar[asset] = bar_time
        try:
            self.shadow_log.parent.mkdir(parents=True, exist_ok=True)
            with self.shadow_log.open("a") as fh:
                fh.write(json.dumps({"ts": time.time(), "asset": asset, "bar": str(bar_time), "p_up": round(p, 5),
                                     "close": last_close}) + "\n")
        except Exception:  # noqa: BLE001
            pass
