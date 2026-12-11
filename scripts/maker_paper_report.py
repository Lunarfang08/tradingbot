"""Summarize simulated maker fills, timeout fallbacks and adverse selection."""
import argparse
from pathlib import Path

from agents.meta.evaluation import read_frame, wilson
from shared.ledger import DEFAULT_DB


def report(path):
    rows = read_frame(path, "SELECT * FROM maker_paper", tables=("maker_paper",))
    if rows.empty:
        return "Insufficient paper maker data."
    known = rows[~rows.status.isin(("waiting", "open", "missing_quotes"))]
    maker = known[known.status == "maker_filled"]
    count, fills = len(known), len(maker)
    interval = wilson(fills, count)
    adverse = maker.adverse_bps.dropna()
    adverse_text = f"{adverse.mean():.3f} bps over {len(adverse)} fills" if len(adverse) else "unavailable"
    return (f"Paper maker fills {fills}/{count} resolved, Wilson 95% {interval}. "
            f"Simulated fallback fills {(rows.status == 'fallback_filled').sum()}. "
            f"Open or missing quotes {len(rows) - count}. "
            f"Mean post-fill adverse selection {adverse_text} (positive is adverse for a buy).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    print(report(args.db))


if __name__ == "__main__":
    main()
