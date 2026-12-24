"""Парный бутстрэп разности долей побед. Единица пересэмплирования — seed."""

import argparse
import csv
from pathlib import Path

import numpy as np

from .report import load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    tables = load(folder)
    groups = sorted({r["pool"] for r in tables["arena"]})
    seeds = sorted({int(r["seed"]) for r in tables["arena"]})
    outcomes = {}
    for name, rows in tables.items():
        by_game = {(int(r["seed"]), r["pool"]): float(r["win"]) for r in rows}
        if len(by_game) != len(groups) * len(seeds):
            raise ValueError("Нужны одинаковые наборы seed для каждого состава.")
        outcomes[name] = np.array([[by_game[s, p] for p in groups] for s in seeds])
    pairs = [
        ("arena", "no_station_offers"),
        ("arena", "no_offers"),
        ("cem", "value"),
        ("cem", "capital_cem"),
        ("arena", "cem"),
    ]
    # Общие индексы сохраняют зависимость результатов всех версий и троек от seed.
    with (folder / "paired_differences.csv").open("w", encoding="utf-8", newline="") as out:
        w = csv.writer(out)
        w.writerow(["variant", "control", "pool", "delta_pp", "ci95_low_pp", "ci95_high_pp"])
        for a, b in pairs:
            if a not in outcomes or b not in outcomes:
                continue
            d = outcomes[a] - outcomes[b]
            comparisons = list(zip(groups, d.T))
            if len(groups) > 1:
                comparisons.append(("".join(groups), d.mean(axis=1)))
            for label, group in comparisons:
                rng = np.random.default_rng(42)
                means = []
                for _ in range(100):
                    samples = rng.integers(0, len(seeds), (100, len(seeds)), dtype=np.int32)
                    means.extend(group[samples].mean(axis=1) * 100)
                lo, hi = np.percentile(means, [2.5, 97.5])
                w.writerow([a, b, label, *[f"{x:.3f}" for x in (group.mean() * 100, lo, hi)]])


if __name__ == "__main__":
    main()
