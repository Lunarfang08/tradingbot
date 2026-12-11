#!/usr/bin/env python3
"""Merge downloaded Binance 1m kline zips (data/binance_1m) into one CSV per symbol."""
import sys, glob, zipfile
from pathlib import Path
import pandas as pd
ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "data" / "binance_1m"
cols = ["open_time","open","high","low","close","volume","ct","qv","n","tb","tq","ig"]
for sym in sorted({Path(f).name.split("-")[0] for f in glob.glob(str(D/"*.zip"))}):
    parts = []
    for z in sorted(glob.glob(str(D/f"{sym}-1m-*.zip"))):
        with zipfile.ZipFile(z) as zf:
            parts.append(pd.read_csv(zf.open(zf.namelist()[0]), header=None, names=cols, usecols=range(6)))
    df = pd.concat(parts)
    t = df.open_time.astype("int64")
    unit = "us" if t.iloc[0] > 1e14 else "ms"
    df["timestamp"] = pd.to_datetime(t, unit=unit, utc=True)
    df = df.drop(columns="open_time").drop_duplicates("timestamp").sort_values("timestamp")
    df = df[["timestamp","open","high","low","close","volume"]]
    out = D / f"{sym.lower()}_1m.csv"
    df.to_csv(out, index=False)
    gaps = (df.timestamp.diff() > pd.Timedelta("1min")).sum()
    print(sym, len(df), df.timestamp.iloc[0], "->", df.timestamp.iloc[-1], "gaps:", gaps)
