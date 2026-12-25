"""Обучение V по победителю партии. Параметры нормировки одинаковы для всех мест."""

import json
from collections import Counter

import numpy as np
from scipy.optimize import minimize
from scipy.special import logsumexp, softmax

from .data import SELL_GRID
from .value import NAMES, encode, features


def pack(records):
    samples, outcome, mask = [], [], []
    for _, _, positions, _, winners in records:
        for _, _, cash, owners, levels, pledged, *_ in positions:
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
    output = []
    for complete in (0, 1):
        for shared in (0, 1):
            table = []
            for price in SELL_GRID:
                key = complete, shared, round(100 * price)
                yes, other, no = [events[key + (r,)] for r in ("accept", "counter", "reject")]
                if yes + other + no:
                    table.append(
                        [
                            key[-1],
                            round((yes + 1) / (yes + no + other + 3), 5),
                            round((other + 1) / (yes + no + other + 3), 5),
                        ]
                    )
            # Индекс 2 * complete + shared, строки — цена в %, P(согласие), P(встречное).
            output.append(table)
    return output


def fit_model(path):
    with path.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    if len(rows) < 30 or len({r[0] for r in rows}) != len(rows):
        raise ValueError("Нужно хотя бы 30 партий без повторяющихся seed.")
    # Все позиции одной партии принадлежат только одной выборке.
    cut = len(rows) * 8 // 10
    train, test = rows[:cut], rows[cut:]
    w = fit(pack(train))
    if w[0] <= 0:
        raise ValueError("Обучение дало неположительный вес cash. Нужна более крупная выборка.")
    x, y, mask = pack(test)
    logits = x @ w + mask
    loss = (logsumexp(logits, axis=1) - (logits * y).sum(1)).mean()
    print(f"Log loss на {len(test)} отложенных партиях: {loss:.4f}")
    return {
        "weights": dict(zip(NAMES, w.tolist())),
        "seller": acceptance(train),
        "policy": {},
    }
