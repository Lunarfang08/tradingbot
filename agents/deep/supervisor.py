"""Supervisor for the deep-agent desk.

Roles follow the approach traders usually use:
  - fundamental sets the direction (longer-term view) and is required;
  - technical must agree with it (entry timing);
  - sentiment must not oppose it (final check; neutral is fine).

A trade is taken only when the combined confidence reaches min_confidence. The thresholds
are fixed before any backtest is run; they are not tuned on results.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

NEUTRAL_SENTIMENT_CONF = 0.5


@dataclass(frozen=True)
class DeskConfig:
    min_confidence: float = 0.60


def combine(votes: pd.DataFrame, cfg: DeskConfig = DeskConfig()) -> pd.DataFrame:
    """votes: columns tech_dir, tech_conf, fund_dir, fund_conf, sent_dir, sent_conf.

    Returns columns direction, confidence, reason, indexed like votes.
    """
    fd = votes["fund_dir"]
    td = votes["tech_dir"]
    sd = votes["sent_dir"]

    has_view = fd != 0
    tech_agrees = has_view & (td == fd)
    sent_ok = sd.eq(0) | sd.eq(fd)
    passes_roles = has_view & tech_agrees & sent_ok

    sent_conf = votes["sent_conf"].where(sd == fd, NEUTRAL_SENTIMENT_CONF)
    confidence = (votes["tech_conf"] + votes["fund_conf"] + sent_conf) / 3.0

    enter = passes_roles & (confidence >= cfg.min_confidence)
    direction = fd.where(enter, 0).astype(int)

    reason = pd.Series("fundamental_no_view", index=votes.index, dtype=object)
    reason[has_view & ~tech_agrees] = "technical_disagrees"
    reason[tech_agrees & ~sent_ok] = "sentiment_opposes"
    reason[passes_roles & (confidence < cfg.min_confidence)] = "below_min_confidence"
    reason[enter] = "entry"

    return pd.DataFrame(
        {"direction": direction, "confidence": confidence.where(enter, 0.0), "reason": reason},
        index=votes.index,
    )
