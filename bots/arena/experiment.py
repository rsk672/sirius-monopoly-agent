"""Полная проверка версий на одном расписании. По умолчанию 6 × 3 × 480 партий."""

import argparse
from pathlib import Path

from . import bench
from .bot import MODELS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--start", type=int, default=4100000)
    parser.add_argument("--games", type=int, default=480)
    parser.add_argument("--pools", default="ABC")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    versions = {
        "arena": [],
        "value": ["--model", str(MODELS / "value.json")],
        "cem": ["--model", str(MODELS / "champion.json")],
        "capital_cem": ["--model", str(MODELS / "capital_cem.json")],
        "no_station_offers": ["--no-station-offers"],
        "no_offers": ["--no-trade"],
    }
    common = [
        "--start",
        str(args.start),
        "--games",
        str(args.games),
        "--pools",
        args.pools,
        "--workers",
        str(args.workers),
    ]
    for name, options in versions.items():
        print(name, flush=True)
        bench.main([str(args.out / f"{name}.csv"), *common, *options])


if __name__ == "__main__":
    main()
