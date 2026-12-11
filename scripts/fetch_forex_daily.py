#!/usr/bin/env python3
"""Download free daily forex, macro and positioning data into data/forex_daily/.

Sources (no API keys needed):
  - EUR/USD daily reference rate: European Central Bank (data-api.ecb.europa.eu)
  - Fed funds, ECB deposit rate, US CPI, euro-area HICP: FRED CSV endpoints
  - Positioning: CFTC Commitments of Traders, legacy futures-only annual files

Outputs:
  data/forex_daily/eurusd_ecb_daily.csv          date,close
  data/forex_daily/fred_<SERIES>.csv             observation_date,<SERIES>
  data/forex_daily/cot_eurofx_legacy.csv         report_date,noncomm_long,noncomm_short

Run:  python scripts/fetch_forex_daily.py
"""

from __future__ import annotations

import csv
import io
import sys
import time
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "forex_daily"
UA = "tradingbot-research/1.0"

ECB_URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?format=csvdata"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
COT_URL = "https://www.cftc.gov/files/dea/history/deacot{year}.zip"
COT_MARKET = "EURO FX - CHICAGO MERCANTILE EXCHANGE"
FRED_SERIES = ["FEDFUNDS", "ECBDFR", "CPIAUCSL", "CP0000EZ19M086NEST"]


def _get(url: str, timeout: int = 120, retries: int = 3) -> bytes:
    """GET a fixed public URL, retrying transient network resets."""
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed public URLs
                return resp.read()
        except OSError as exc:  # includes ConnectionResetError and timeouts
            last = exc
            time.sleep(2 * attempt)
    raise RuntimeError(f"GET failed after {retries} tries: {url}") from last


def fetch_ecb_eurusd() -> int:
    text = _get(ECB_URL).decode("utf-8")
    rows = []
    for rec in csv.DictReader(io.StringIO(text)):
        val = rec.get("OBS_VALUE", "").strip()
        if not val or val in {"", "NaN", "ND"}:
            continue
        rows.append((rec["TIME_PERIOD"], float(val)))
    out = OUT / "eurusd_ecb_daily.csv"
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "close"])
        w.writerows(rows)
    return len(rows)


def fetch_fred(series_id: str) -> int:
    raw = _get(FRED_URL.format(sid=series_id)).decode("utf-8")
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    rows = 0
    out = OUT / f"fred_{series_id}.csv"
    with out.open("w", newline="") as f:
        f.write("\n".join(lines) + "\n")
        rows = len(lines) - 1
    return rows


def fetch_cot(years: range) -> int:
    rows: list[tuple[str, int, int]] = []
    for year in years:
        try:
            blob = _get(COT_URL.format(year=year), timeout=300)
        except Exception as exc:  # noqa: BLE001 - keep going if one year is missing
            print(f"  COT {year}: skipped ({exc})", file=sys.stderr)
            continue
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            members = [n for n in z.namelist() if n.lower().endswith(".txt")]
            if not members:
                print(f"  COT {year}: no .txt file in archive", file=sys.stderr)
                continue
            with z.open(members[0]) as f:
                reader = csv.reader(io.TextIOWrapper(f, encoding="utf-8", errors="replace"))
                header = [h.strip() for h in next(reader)]
                try:
                    idx_name = header.index("Market and Exchange Names")
                    idx_date = header.index("As of Date in Form YYYY-MM-DD")
                    idx_long = header.index("Noncommercial Positions-Long (All)")
                    idx_short = header.index("Noncommercial Positions-Short (All)")
                except ValueError:
                    print(f"  COT {year}: unexpected column layout, skipped", file=sys.stderr)
                    continue
                for rec in reader:
                    if len(rec) <= idx_short:
                        continue
                    if rec[idx_name].strip().upper() != COT_MARKET:
                        continue
                    rows.append((rec[idx_date].strip(), int(rec[idx_long]), int(rec[idx_short])))
    rows.sort()
    out = OUT / "cot_eurofx_legacy.csv"
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["report_date", "noncomm_long", "noncomm_short"])
        w.writerows(rows)
    return len(rows)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    print("ECB EUR/USD daily:", fetch_ecb_eurusd(), "rows")
    for sid in FRED_SERIES:
        print(f"FRED {sid}:", fetch_fred(sid), "rows")
    this_year = date.today().year
    print("CFTC EURO FX legacy COT:", fetch_cot(range(2006, this_year + 1)), "weekly rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
