#!/usr/bin/env python3
"""Download public Binance klines (data.binance.vision monthly zips) -> data/binance_long/<sym>_<tf>.csv"""
import io, sys, zipfile, concurrent.futures as cf
from datetime import date
from pathlib import Path
import pandas as pd, requests
OUT = Path(__file__).resolve().parents[1] / "data" / "binance_long"; OUT.mkdir(parents=True, exist_ok=True)
COLS = ["open_time","open","high","low","close","volume","close_time","qav","trades","tbb","tbq","ignore"]
def months(start, end):
    y, m = start
    while (y, m) <= end:
        yield y, m; m += 1
        if m == 13: y, m = y+1, 1
def get(sym, tf, y, m):
    url = f"https://data.binance.vision/data/spot/monthly/klines/{sym}/{tf}/{sym}-{tf}-{y}-{m:02d}.zip"
    try:
        r = requests.get(url, timeout=60)
        if r.status_code != 200: return None
        z = zipfile.ZipFile(io.BytesIO(r.content)); df = pd.read_csv(z.open(z.namelist()[0]), header=None, names=COLS)
        return df
    except Exception: return None
def fetch(sym, tf, start, end):
    jobs = list(months(start, end)); frames = []
    with cf.ThreadPoolExecutor(8) as ex:
        for df in ex.map(lambda ym: get(sym, tf, *ym), jobs):
            if df is not None: frames.append(df)
    if not frames: print(sym, tf, "no data"); return
    df = pd.concat(frames); ot = df.open_time.astype("int64")
    ot = ot.where(ot < 1e14, ot // 1000)  # 2025+ files use microseconds
    df["timestamp"] = pd.to_datetime(ot, unit="ms", utc=True)
    df = df.drop_duplicates("timestamp").sort_values("timestamp")[["timestamp","open","high","low","close","volume"]]
    df.to_csv(OUT / f"{sym.lower()}_{tf}.csv", index=False); print(sym, tf, len(df), df.timestamp.iloc[0].date(), df.timestamp.iloc[-1].date())
if __name__ == "__main__":
    today = date.today(); end = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    for s in ("BTCUSDT","ETHUSDT","BNBUSDT","SOLUSDT","XRPUSDT","ADAUSDT","DOGEUSDT"): fetch(s, "1d", (2020,1), end)
    for s in ("BTCUSDT","ETHUSDT"): fetch(s, "1h", (2022,1), end)
