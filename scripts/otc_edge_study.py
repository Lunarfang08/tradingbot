"""Test serial dependence in sparse, time-ordered OTC minute returns."""
import argparse
from math import erfc, sqrt
from pathlib import Path

import numpy as np
import pandas as pd


def p_value(z):
    return erfc(abs(z) / sqrt(2))


def adjust_bh(p_values):
    values = np.asarray(p_values)
    order = np.argsort(values)
    ranks = np.arange(1, len(order) + 1)
    adjusted = np.empty(len(order))
    adjusted[order] = np.minimum.accumulate((values[order] * len(order) / ranks)[::-1])[::-1].clip(0, 1)
    return adjusted


def test_returns(returns, segments):
    r = np.asarray(returns, dtype=float)
    segment = np.asarray(segments)
    centered = r - r.mean()
    squares = centered ** 2
    variance = squares.sum()
    if len(r) < 60 or not variance:
        return
    correlations = {}
    for lag in range(1, 10):
        valid = segment[lag:] == segment[:-lag]
        if valid.sum() < 20:
            break
        a, b = centered[lag:][valid], centered[:-lag][valid]
        rho = float((a @ b) / np.sqrt((a @ a) * (b @ b))) if (a @ a) * (b @ b) else 0.0
        correlations[lag] = rho
        if lag <= 5:
            se = sqrt((1 + 2 * sum(correlations[j] ** 2 for j in range(1, lag))) / valid.sum())
            yield f"ACF({lag})", rho, p_value(rho / se), f"±{1.96 * se:.4g}"
    for q in (2, 5, 10):
        windows = np.lib.stride_tricks.sliding_window_view(centered, q)
        valid = segment[q - 1:] == segment[:1 - q]
        if valid.sum() < 20:
            continue
        denominator = q * valid.sum() * (1 - q / len(r))
        vr = (np.sum(windows[valid].sum(axis=1) ** 2) / denominator) / (variance / (len(r) - 1))
        robust = sum((2 * (q - j) / q) ** 2
                     * np.sum(squares[j:] * squares[:-j] * (segment[j:] == segment[:-j])) / variance ** 2
                     for j in range(1, q))
        if robust > 0:
            yield f"VR({q})", vr, p_value((vr - 1) / sqrt(robust)), ""
    observed = mean = var = 0.0
    for run in np.split(r, np.flatnonzero(np.diff(segment)) + 1):
        signs = run[run != 0] > 0
        n = len(signs)
        if n < 2:
            continue
        pos = signs.sum()
        twice = 2 * pos * (n - pos)
        observed += 1 + np.count_nonzero(signs[1:] != signs[:-1])
        mean += 1 + twice / n
        var += twice * (twice - n) / (n * n * (n - 1))
    if var > 0:
        z = (observed - mean) / sqrt(var)
        yield "Runs", z, p_value(z), ""


def study(ticks):
    values = ticks.copy()
    values["minute"] = pd.to_datetime(values.event_ts, unit="s", utc=True).dt.floor("min")
    values = values[(values.price > 0) & np.isfinite(values.price)
                    & values.asset.astype(str).str.endswith("_OTC")]
    closed = values.sort_values(["event_ts", "received_ts"]).groupby(["asset", "minute"]).price.last().reset_index()
    rows = []
    for asset, quotes in closed.groupby("asset"):
        quotes = quotes.copy()
        contiguous = quotes.minute.diff().eq(pd.Timedelta(minutes=1))
        same_hour = quotes.minute.dt.floor("h").eq(quotes.minute.shift().dt.floor("h"))
        quotes["segment"] = (~contiguous | ~same_hour).cumsum()
        quotes["return"] = np.log(quotes.price).diff().where(contiguous & same_hour)
        for hour, bucket in quotes.dropna(subset=["return"]).groupby(quotes.minute.dt.hour):
            for name, value, p, band in test_returns(bucket["return"], bucket.segment):
                rows.append((asset, hour, name, len(bucket), value, p, band))
    return rows


def report(ticks, alpha=0.05):
    rows = study(ticks)
    selected = [(row, q) for row, q in zip(rows, adjust_bh([r[5] for r in rows])) if q <= alpha]
    lines = ["# Quotex OTC serial-dependence study", "",
             f"Ran {len(rows)} tests across assets and UTC hourly buckets. "
             f"Benjamini–Hochberg false discovery threshold {alpha:g}. "
             "Returns use consecutive observed minute closes within each UTC hour.", ""]
    if not selected:
        lines.append("No significant structure found." if rows else
                     "Insufficient contiguous data to assess significant structure.")
    else:
        lines += ["| Asset | UTC hour | Test | Returns | Estimate | p | Adjusted p | Bartlett 95% band |",
                  "| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |"]
        for (asset, hour, test, n, estimate, p, band), q in sorted(selected, key=lambda item: item[1]):
            lines.append(f"| {asset} | {hour:02d} | {test} | {n} | {estimate:.5g} | {p:.4g} | {q:.4g} | {band} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("logs/otc_ticks.csv"))
    parser.add_argument("--output", type=Path, default=Path("reports/otc_edge_study.md"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = (report(pd.read_csv(args.input)) if args.input.is_file() else
            "# Quotex OTC serial-dependence study\n\nInsufficient data. No OTC tick recording was found.\n")
    args.output.write_text(text, encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
