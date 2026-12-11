"""Load the daily forex, macro and positioning files written by scripts/fetch_forex_daily.py.

Every series is placed on the EUR/USD trading calendar with a publication lag, so a
value only becomes visible on the day it would have been published. This is the main
guard against look-ahead bias in the fundamental and sentiment agents.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "data" / "forex_daily"

# Publication lags (calendar days) between a value's reference date and when it is known.
LAG_DAILY_RATE_DAYS = 1  # policy rates are known the next day
LAG_MONTHLY_RATE_DAYS = 35  # monthly fed funds average is known after month end
LAG_MONTHLY_CPI_DAYS = 45  # CPI / HICP are published weeks after the reference month
LAG_COT_DAYS = 3  # COT positions are as of Tuesday, published Friday


@dataclass(frozen=True)
class ForexData:
    calendar: pd.DatetimeIndex  # EUR/USD trading days (ECB reference rate dates)
    close: pd.Series  # EUR/USD daily close, indexed by calendar
    fed_funds: pd.Series  # on calendar, known with lag
    ecb_depo: pd.Series
    us_cpi: pd.Series
    ez_hicp: pd.Series
    cot_long: pd.Series
    cot_short: pd.Series


def _read_series(path: Path, value_col: str | None = None) -> pd.Series:
    df = pd.read_csv(path)
    date_col = df.columns[0]
    val_col = value_col or df.columns[1]
    s = pd.to_numeric(df[val_col], errors="coerce")
    s.index = pd.to_datetime(df[date_col])
    return s.dropna().sort_index()


def _asof_on_calendar(series: pd.Series, calendar: pd.DatetimeIndex, lag_days: int) -> pd.Series:
    """Value known on each calendar day: last observation whose date + lag is <= that day."""
    known = pd.DataFrame(
        {"known_from": series.index + pd.Timedelta(days=lag_days), "value": series.values}
    ).sort_values("known_from")
    cal = pd.DataFrame({"day": calendar}).sort_values("day")
    merged = pd.merge_asof(cal, known, left_on="day", right_on="known_from", direction="backward")
    out = pd.Series(merged["value"].values, index=calendar, name=series.name)
    return out


def load(data_dir: Path = DEFAULT_DIR) -> ForexData:
    eur = _read_series(data_dir / "eurusd_ecb_daily.csv", "close")
    calendar = eur.index

    fed = _read_series(data_dir / "fred_FEDFUNDS.csv")
    depo = _read_series(data_dir / "fred_ECBDFR.csv")
    cpi = _read_series(data_dir / "fred_CPIAUCSL.csv")
    hicp = _read_series(data_dir / "fred_CP0000EZ19M086NEST.csv")

    cot = pd.read_csv(data_dir / "cot_eurofx_legacy.csv")
    cot["report_date"] = pd.to_datetime(cot["report_date"])
    cot = cot.set_index("report_date").sort_index()

    return ForexData(
        calendar=calendar,
        close=eur,
        fed_funds=_asof_on_calendar(fed, calendar, LAG_MONTHLY_RATE_DAYS),
        ecb_depo=_asof_on_calendar(depo, calendar, LAG_DAILY_RATE_DAYS),
        us_cpi=_asof_on_calendar(cpi, calendar, LAG_MONTHLY_CPI_DAYS),
        ez_hicp=_asof_on_calendar(hicp, calendar, LAG_MONTHLY_CPI_DAYS),
        cot_long=_asof_on_calendar(
            pd.Series(cot["noncomm_long"].values, index=cot.index), calendar, LAG_COT_DAYS
        ),
        cot_short=_asof_on_calendar(
            pd.Series(cot["noncomm_short"].values, index=cot.index), calendar, LAG_COT_DAYS
        ),
    )
