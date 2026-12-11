"""Agent 7 — Learner: offline + online weight / min_confidence updates from ledger."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from shared.ledger import Ledger

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


class Learner:
    def __init__(self, agents_cfg: dict, ledger: Ledger | None = None):
        self.agents_cfg = agents_cfg
        self.cfg = agents_cfg.get("learner", {})
        self.ledger = ledger or Ledger()
        self.weights_path = ROOT / self.cfg.get("weights_path", "config/weights.yaml")
        self._settled_since_update = 0

    def run(self, platform: str | None = None) -> dict[str, Any]:
        """Full offline recompute (CLI / nightly)."""
        min_samples = int(self.cfg.get("min_samples", 30))
        return self._recompute(platform, min_samples=min_samples, reason="offline")

    def on_settled(
        self,
        platform: str | None = None,
        *,
        won: bool,
        pnl: float = 0.0,
    ) -> dict[str, Any]:
        """
        Online learn after each settled trade.
        - Always nudge min_confidence after a loss (more careful).
        - Periodically recompute voter weights when enough samples exist.
        """
        if not bool(self.cfg.get("online_enabled", True)):
            return {"updated": False, "reason": "online_disabled"}
        # Caller must only invoke for settled win/loss (never invalid / dry_run / pending).
        if bool(self.cfg.get("settled_results_only", True)):
            # Defensive: won is bool from win/loss path only; pnl=0 with no side still ok.
            pass

        self._settled_since_update += 1
        current = self._load_weights()
        min_conf = float(current.get("min_confidence", 0.80))
        touched = False
        notes: list[str] = []

        loss_step = float(self.cfg.get("online_loss_conf_step", 0.03))
        win_step = float(self.cfg.get("online_win_conf_step", 0.01))
        floor = float(self.cfg.get("online_min_conf_floor", 0.40))
        ceiling = float(self.cfg.get("online_min_conf_ceiling", 0.92))

        if not won:
            new_conf = min(ceiling, min_conf + loss_step)
            if new_conf != min_conf:
                min_conf = new_conf
                touched = True
                notes.append(f"loss_raise_min_conf->{min_conf:.2f}")
        else:
            # Only ease threshold after a win if recent accuracy is strong
            every = int(self.cfg.get("online_every_n_trades", 5))
            if self._settled_since_update >= every:
                rows = self._settled_rows(platform)
                if len(rows) >= int(self.cfg.get("online_min_samples", 10)):
                    wins = sum(1 for r in rows if str(r["result"]).lower() == "win")
                    acc = wins / len(rows) * 100
                    target = float(self.cfg.get("target_accuracy", 95.0))
                    if acc >= target + 1:
                        new_conf = max(floor, min_conf - win_step)
                        if new_conf != min_conf:
                            min_conf = new_conf
                            touched = True
                            notes.append(f"win_ease_min_conf->{min_conf:.2f} acc={acc:.1f}")

        every = int(self.cfg.get("online_every_n_trades", 5))
        force_loss = (not won) and bool(self.cfg.get("online_recompute_on_loss", True))
        should_recompute = self._settled_since_update >= every or force_loss

        out: dict[str, Any] = {
            "updated": False,
            "online": True,
            "won": won,
            "pnl": pnl,
            "notes": notes,
        }

        if should_recompute:
            online_min = int(self.cfg.get("online_min_samples", 10))
            recomputed = self._recompute(
                platform,
                min_samples=online_min,
                reason="online",
                min_conf_override=min_conf if touched else None,
            )
            if recomputed.get("updated"):
                self._settled_since_update = 0
                return {**recomputed, "online": True, "won": won, "notes": notes + ["recomputed_weights"]}
            out.update({k: v for k, v in recomputed.items() if k != "updated"})

        if touched:
            version = int(current.get("version", 1)) + 1
            payload = {
                **current,
                "version": version,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "min_confidence": round(min_conf, 4),
                "changelog": (current.get("changelog") or [])[-20:]
                + [f"v{version} online {'win' if won else 'loss'} min_conf={min_conf:.2f} {' '.join(notes)}"],
            }
            self._write(payload)
            self._settled_since_update = 0
            logger.info("Online learner (nudge): min_confidence=%.2f %s", min_conf, notes)
            return {"updated": True, "online": True, "won": won, **payload, "notes": notes}

        return out

    def _settled_rows(self, platform: str | None) -> list[dict[str, Any]]:
        rows = self.ledger.trades_df_rows(platform)
        return [r for r in rows if str(r.get("result", "")).lower() in {"win", "loss"}
                and r.get("reason") != "execution_test"]

    def _recompute(
        self,
        platform: str | None,
        *,
        min_samples: int,
        reason: str,
        min_conf_override: float | None = None,
    ) -> dict[str, Any]:
        settled = self._settled_rows(platform)
        if len(settled) < min_samples:
            return {
                "updated": False,
                "reason": f"need>={min_samples}_settled_have_{len(settled)}",
                "samples": len(settled),
                "mode": reason,
            }

        agent_hits: dict[str, list[int]] = defaultdict(list)
        with self.ledger._connect() as conn:
            for t in settled:
                did = t.get("decision_id")
                won = 1 if str(t.get("result")).lower() == "win" else 0
                if not did:
                    continue
                votes = conn.execute(
                    "SELECT agent, side, confidence FROM agent_votes WHERE decision_id = ?",
                    (did,),
                ).fetchall()
                trade_side = str(t.get("direction", "")).upper()
                for v in votes:
                    if str(v["side"]).upper() == trade_side and float(v["confidence"] or 0) > 0:
                        agent_hits[v["agent"]].append(won)

        scores: dict[str, float] = {}
        for agent, hits in agent_hits.items():
            if not hits:
                continue
            acc = sum(hits) / len(hits)
            scores[agent] = max(0.05, acc)
        if not scores:
            return {"updated": False, "reason": "no_vote_joins", "samples": len(settled), "mode": reason}

        total = sum(scores.values()) or 1.0
        weights = {k: round(v / total, 4) for k, v in scores.items()}
        # Never drop configured voters (prevents CALL-only collapse when one voter dominates)
        defaults = self.agents_cfg.get("voters") or {}
        if defaults:
            for k, raw in defaults.items():
                base = float(raw.get("weight", 0.25) if isinstance(raw, dict) else raw)
                learned = float(weights.get(k, 0.0))
                # Floor each voter at half its configured weight so the council stays multi-sided
                weights[k] = max(learned, base * 0.5)
            t2 = sum(weights.values()) or 1.0
            weights = {k: round(v / t2, 4) for k, v in weights.items()}

        wins = sum(1 for r in settled if str(r["result"]).lower() == "win")
        acc = wins / len(settled) * 100
        target = float(self.cfg.get("target_accuracy", 95.0))
        current = self._load_weights()
        floor = float(self.cfg.get("online_min_conf_floor", 0.40))
        ceiling = float(self.cfg.get("online_min_conf_ceiling", 0.92))
        if min_conf_override is not None:
            min_conf = float(min_conf_override)
        else:
            min_conf = float(current.get("min_confidence", 0.80))
            if acc < target:
                min_conf = min(ceiling, min_conf + 0.02)
            elif acc > target + 2 and len(settled) < int(self.cfg.get("min_trades_per_14d", 100)):
                min_conf = max(floor, min_conf - 0.02)
        min_conf = max(floor, min(ceiling, min_conf))

        version = int(current.get("version", 1)) + 1
        payload = {
            "version": version,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "min_confidence": round(min_conf, 4),
            "voters": weights,
            "stats": {"accuracy_percent": round(acc, 2), "samples": len(settled)},
            "changelog": (current.get("changelog") or [])[-20:]
            + [f"v{version} {reason} acc={acc:.2f}% samples={len(settled)} min_conf={min_conf:.2f}"],
        }
        self._write(payload)
        logger.info("Learner wrote %s (%s)", self.weights_path, reason)
        return {"updated": True, "mode": reason, **payload}

    def _write(self, payload: dict[str, Any]) -> None:
        self.weights_path.parent.mkdir(parents=True, exist_ok=True)
        self.weights_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    def _load_weights(self) -> dict[str, Any]:
        if not self.weights_path.exists():
            return {"version": 1, "min_confidence": 0.80, "voters": {}, "changelog": []}
        return yaml.safe_load(self.weights_path.read_text(encoding="utf-8")) or {}


def main() -> int:
    import argparse
    import sys

    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from shared.config_loader import load_env, load_yaml

    parser = argparse.ArgumentParser(description="Sentinel Desk offline Learner")
    parser.add_argument("--platform", default=None)
    args = parser.parse_args()
    load_env()
    cfg = load_yaml("config/agents.yaml")
    result = Learner(cfg).run(args.platform)
    print(result)
    return 0 if result.get("updated") or "need>=" in str(result.get("reason", "")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
