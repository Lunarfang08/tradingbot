from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from agents.deep.analysts import technical
from agents.deep.base import Vote
from agents.deep.data import ForexData, _asof_on_calendar
from agents.deep.analysts import fundamental, sentiment
from agents.deep.supervisor import DeskConfig, combine


def _votes(**kw) -> pd.DataFrame:
    base = dict(
        tech_dir=1, tech_conf=0.9,
        fund_dir=1, fund_conf=0.9,
        sent_dir=0, sent_conf=0.0,
    )
    base.update(kw)
    return pd.DataFrame([base], index=pd.date_range("2020-01-01", periods=1))


def test_vote_rejects_bad_values():
    with pytest.raises(ValueError):
        Vote(2, 0.5)
    with pytest.raises(ValueError):
        Vote(1, 1.5)


def test_supervisor_enters_when_all_roles_agree():
    out = combine(_votes(), DeskConfig(min_confidence=0.6))
    assert out["direction"].iloc[0] == 1
    assert out["reason"].iloc[0] == "entry"


def test_supervisor_needs_a_fundamental_view():
    out = combine(_votes(fund_dir=0, fund_conf=0.0))
    assert out["direction"].iloc[0] == 0
    assert out["reason"].iloc[0] == "fundamental_no_view"


def test_supervisor_blocks_when_technical_disagrees():
    out = combine(_votes(tech_dir=-1))
    assert out["direction"].iloc[0] == 0
    assert out["reason"].iloc[0] == "technical_disagrees"


def test_supervisor_blocks_when_sentiment_opposes():
    out = combine(_votes(sent_dir=-1, sent_conf=0.9))
    assert out["direction"].iloc[0] == 0
    assert out["reason"].iloc[0] == "sentiment_opposes"


def test_supervisor_blocks_low_confidence():
    out = combine(_votes(tech_conf=0.5, fund_conf=0.5), DeskConfig(min_confidence=0.9))
    assert out["direction"].iloc[0] == 0
    assert out["reason"].iloc[0] == "below_min_confidence"


def test_publication_lag_hides_value_until_it_is_known():
    calendar = pd.date_range("2020-01-01", periods=10, freq="D")
    series = pd.Series([1.0, 2.0], index=pd.to_datetime(["2020-01-01", "2020-01-05"]), name="x")
    out = _asof_on_calendar(series, calendar, lag_days=2)
    # 2020-01-01 value becomes known 2020-01-03; the 2020-01-05 value becomes known 2020-01-07
    assert pd.isna(out.loc["2020-01-02"])
    assert out.loc["2020-01-03"] == 1.0
    assert out.loc["2020-01-06"] == 1.0
    assert out.loc["2020-01-07"] == 2.0


def test_technical_is_causal():
    """Changing prices after day t must not change the technical vote on day t."""
    rng = np.random.default_rng(3)
    close = pd.Series(1.1 + np.cumsum(rng.normal(0, 0.004, 400)), index=pd.date_range("2000-01-01", periods=400))
    base = technical(close)
    perturbed = close.copy()
    perturbed.iloc[300:] = perturbed.iloc[300:] * 1.5  # huge change in the future
    alt = technical(perturbed)
    pd.testing.assert_frame_equal(base.iloc[:300], alt.iloc[:300])


def _synthetic_data(n: int = 1500, seed: int = 11) -> ForexData:
    rng = np.random.default_rng(seed)
    cal = pd.date_range("2005-01-03", periods=n, freq="B")
    close = pd.Series(1.2 + np.cumsum(rng.normal(0, 0.005, n)), index=cal)
    flat = pd.Series(2.0, index=cal)
    trend = pd.Series(np.linspace(0, 12, n), index=cal)  # ~0.5 pp per quarter, above threshold
    return ForexData(
        calendar=cal,
        close=close,
        fed_funds=trend,
        ecb_depo=flat,
        us_cpi=pd.Series(100.0 * (1.001 ** np.arange(n)), index=cal),
        ez_hicp=pd.Series(100.0 * (1.001 ** np.arange(n)), index=cal),
        cot_long=pd.Series(rng.integers(1000, 5000, n).astype(float), index=cal),
        cot_short=pd.Series(rng.integers(1000, 5000, n).astype(float), index=cal),
    )


def test_fundamental_rising_us_rate_advantage_gives_short_eur():
    data = _synthetic_data()
    out = fundamental(data)
    # rate differential rises steadily, so the rate sub-signal is short EUR/USD
    later = out.iloc[700:]
    assert (later["direction"] <= 0).all() or (later["direction"] == 0).all()
    assert (later["direction"] == -1).any()


def test_sentiment_is_contrarian_at_extremes():
    data = _synthetic_data()
    out = sentiment(data, window=200, min_periods=100)
    assert set(out["direction"].unique()) <= {-1, 0, 1}
    assert ((out["direction"] == 0) | (out["confidence"] >= 0.5)).all()
    assert ((out["direction"] != 0) | (out["confidence"] == 0)).all()
