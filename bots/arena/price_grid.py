"""Исключить цены, где более дешёвое предложение не хуже по оценке отклика."""

import argparse
import json
from pathlib import Path


def prune(model):
    for grid in model["seller"].values():
        best = 0
        for price, (accepted, counter, n) in sorted(grid.items(), key=lambda x: int(x[0])):
            value = accepted + model["policy"].get("counter", 0) * counter
            if value > best and n:
                best = value
            else:
                del grid[price]
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.write_text(json.dumps(prune(json.loads(args.model.read_text())), indent=2) + "\n")


if __name__ == "__main__":
    main()
