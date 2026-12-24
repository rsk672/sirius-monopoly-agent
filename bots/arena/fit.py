"""Обучение V по победителю партии. Параметры нормировки одинаковы для всех мест."""

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp, softmax

from .data import SELL_GRID
from .value import NAMES, encode, features


def pack(records):
    samples, outcome, mask = [], [], []
    for _, _, positions, _, winners in records:
        for _, _, cash, owners, levels, pledged in positions:
            samples.append(
                [
                    features(c, encode(owners, levels, pledged, i)) if c >= 0 else [0] * len(NAMES)
                    for i, c in enumerate(cash)
                ]
            )
            outcome.append([(i in winners) / len(winners) for i in range(len(cash))])
            mask.append([0 if c >= 0 else -1e9 for c in cash])
    return np.array(samples), np.array(outcome), np.array(mask)


def fit(train):
    x, y, mask = train

    def objective(w):
        logits = x @ w + mask
        ce = logsumexp(logits, axis=1) - (logits * y).sum(1)
        grad = np.einsum("ijk,ij->k", x, softmax(logits, axis=1) - y) / len(x)
        l2 = 0.0007
        return ce.mean() + 0.5 * l2 * (w @ w), grad + l2 * w

    result = minimize(
        objective,
        np.zeros(x.shape[-1]),
        jac=True,
        method="L-BFGS-B",
        options={"maxiter": 600, "ftol": 1e-10},
    )
    if not result.success:
        raise RuntimeError(result.message)
    return result.x


def acceptance(train):
    # Априорное сглаживание защищает от нулевых оценок в редких ячейках.
    events = Counter((a, b, c, r) for row in train for a, b, c, r in row[3])
    output = {}
    for complete in (0, 1):
        for shared in (0, 1):
            table = {}
            for price in SELL_GRID:
                key = complete, shared, round(100 * price)
                yes, other, no = [events[key + (r,)] for r in ("accept", "counter", "reject")]
                table[str(key[-1])] = [
                    round((yes + 1) / (yes + no + other + 3), 5),
                    round((other + 1) / (yes + no + other + 3), 5),
                    yes + other + no,
                ]
            output[str(2 * complete + shared)] = table
    return output


def metrics(data, w):
    x, y, mask = data
    p = softmax(x @ w + mask, axis=1)
    return {
        "positions": len(x),
        "four_alive": int(np.sum((mask == 0).all(1))),
        "loss": float(-(np.log(p.clip(1e-12)) * y).sum() / len(x)),
        "top1": float(y[np.arange(len(y)), p.argmax(1)].mean()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    with args.input.open() as f:
        rows = [json.loads(line) for line in f]
    n = len(rows)
    if n < 30 or len({r[0] for r in rows}) != n:
        parser.error("Нужно хотя бы 30 партий без повторяющихся seed.")
    train, valid, test = rows[: n * 8 // 10], rows[n * 8 // 10 : n * 9 // 10], rows[n * 9 // 10 :]
    w = fit(pack(train))
    if w[0] <= 0:
        parser.error("Обучение дало неположительный вес cash. Нужна более крупная выборка.")
    results = {
        "train_games": len(train),
        "offers": sum(len(r[3]) for r in train),
        "validation": metrics(pack(valid), w),
        "test": metrics(pack(test), w),
    }
    model = {
        "weights": dict(zip(NAMES, w.tolist())),
        "seller": acceptance(train),
        "policy": {},
        "data": results,
    }
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(json.dumps(model, indent=2) + "\n")
    print(results, model["weights"])


if __name__ == "__main__":
    main()
