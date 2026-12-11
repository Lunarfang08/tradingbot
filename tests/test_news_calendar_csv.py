"""Sanity-check news calendar CSV used by Exness Filters.mqh."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def test_news_calendar_has_required_columns():
    path = ROOT / "data" / "news_calendar.csv"
    assert path.exists()
    df = pd.read_csv(path)
    cols = {c.lower() for c in df.columns}
    assert {"time_utc", "currency", "impact"}.issubset(cols)
    assert (df["impact"].str.lower() == "high").any()
