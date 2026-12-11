"""Load a calibrated model and apply a block-only, fail-open demo gate."""
import json
import logging
import math
from pathlib import Path

from agents.meta.features import NUMERIC, VERSION
from agents.meta.model import score_one

log = logging.getLogger(__name__)


class MetaGate:
    def __init__(self, platform, cfg):
        self.cfg = cfg
        self.model = None
        self.drifted = False
        self.calibration_checked = False
        self.platform = platform
        self.minimum = float(cfg.get("min_p_win", {}).get(platform, 0.60))
        paths = cfg.get("model_path", {})
        path = paths.get(platform) if isinstance(paths, dict) else paths
        if not path:
            return
        try:
            artifact = json.loads(Path(path).read_text(encoding="utf-8"))
            names = artifact["features"]
            if (artifact["platform"] != platform or artifact["feature_version"] != VERSION or not names
                    or not isinstance(artifact["model_id"], str) or not artifact["model_id"]
                    or any(name not in NUMERIC for name in names)
                    or not math.isfinite(artifact["intercept"])
                    or any(len(artifact[key]) != len(names) or not all(map(math.isfinite, artifact[key]))
                           for key in ("impute", "mean", "scale", "coef"))
                    or min(artifact["scale"]) <= 0
                    or not math.isfinite(artifact["validated_through"])
                    or not 0 <= artifact["threshold"] <= 1):
                raise ValueError("Invalid artifact")
            self.model = artifact
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Meta model unavailable for %s (%s)", platform, type(exc).__name__)

    def score(self, features):
        return score_one(self.model, features) if self.model is not None else None

    def blocks(self, score, payout):
        if (not self.cfg.get("enabled") or self.cfg.get("kill_switch")
                or not self.calibration_checked or self.drifted or self.model is None
                or self.model.get("approved") is not True):
            return False
        return self.would_block(score, payout)

    def would_block(self, score, payout):
        if score is None or self.model is None:
            return False
        threshold = max(self.minimum, self.model["threshold"])
        if self.platform == "quotex":
            if payout is None or not math.isfinite(payout) or payout <= 0:
                return False
            threshold = max(threshold, 1 / (1 + payout / 100))
        return score < threshold

    def refresh_calibration(self, db, platform):
        if self.model is None:
            return
        n = max(1, int(self.cfg.get("calibration_trades", 30)))
        results = db.execute("""
            SELECT c.p_win, t.result FROM candidate_setups c
            JOIN trades t ON t.idempotency_key=c.attempt_key
            LEFT JOIN settlement_receipts r ON r.trade_key=t.idempotency_key
            WHERE c.platform=? AND c.ts>? AND c.p_win IS NOT NULL
              AND c.model_id=? AND t.result IN ('win','loss','flat')
              AND NOT COALESCE(json_extract(t.extra_json,'$.dry_run'),0)
              AND (r.trade_key IS NOT NULL OR json_extract(t.extra_json,'$.fees_complete')=1)
            ORDER BY t.id DESC LIMIT ?
        """, (platform, self.model["validated_through"], self.model["model_id"], n)).fetchall()
        self.calibration_checked = len(results) == n
        if len(results) == n:
            drift = abs(sum(p - (r == "win") for p, r in results) / n)
            if drift > float(self.cfg.get("max_calibration_drift", 0.15)):
                self.drifted = True
