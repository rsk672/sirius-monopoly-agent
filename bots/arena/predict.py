"""Как часто модель определяет будущего победителя по открытой позиции?"""

import argparse
import csv
import json
from pathlib import Path

import numpy as np
from scipy.special import logsumexp

from .bot import MODELS
from .fit import pack
from .value import NAMES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("games", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--model", type=Path, default=MODELS / "value.json")
    args = parser.parse_args()
    with args.games.open() as f:
        rows = [json.loads(line) for line in f]
    test = rows[len(rows) * 9 // 10 :]
    rounds = np.array([pos[0] for row in test for pos in row[2]])
    x, y, mask = pack(test)
    w = json.loads(args.model.read_text())["weights"]
    scores = x @ np.array([w[key] for key in NAMES]) + mask
    capital = x[:, :, NAMES.index("cash")] + x[:, :, NAMES.index("estate")] + mask
    four = (mask == 0).all(1)

    # При равенстве оценок считаем вероятность угадать при случайном выборе из лидеров.
    def accuracy(values, take):
        top = values[take] == values[take].max(axis=1, keepdims=True)
        return float(((top * y[take]).sum(1) / top.sum(1)).mean())

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["round", "positions", "top1_model", "top1_capital", "logloss_model"])
        for label in ["all", *sorted(set(rounds))]:
            take = four if label == "all" else four & (rounds == label)
            if not take.any():
                continue
            ce = logsumexp(scores[take], axis=1) - (scores[take] * y[take]).sum(1)
            writer.writerow(
                [label, take.sum(), accuracy(scores, take), accuracy(capital, take), ce.mean()]
            )


if __name__ == "__main__":
    main()
