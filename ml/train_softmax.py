"""Обучение об общей Softmax-модели по обучающему датасету.

Разделение данных выполняется по исходным партиям/позициям: все результаты
продолжений одной позиции попадают только в train или только в test.
Нормализация признаков рассчитывается только по обучающей выборке и
сохраняется вместе с весами модели. L2-регуляризация не применяется (λ = 0).

Запуск из корня проекта::

    python3 -m ml.train_softmax \
        --dataset ml/data/dataset.jsonl \
        --output ml/data/model.json
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
from dataclasses import replace
import json
import math
from pathlib import Path
from random import Random
from typing import Any

import numpy as np
from scipy.optimize import minimize

from ml.dataset.stats import load_records
from ml.features import FEATURE_COUNT, FEATURE_SCHEMA_VERSION
from ml.model import SoftmaxModel

DEFAULT_TEST_FRACTION = 0.2
DEFAULT_SPLIT_SEED = 20260401
DEFAULT_MAX_ITER = 1000
DEFAULT_GTOL = 1e-8
DEFAULT_FTOL = 1e-12
CONSTANT_STD_EPSILON = 1e-12


def _record_data(record: dict) -> tuple[list[tuple[float, ...]], list[int], int]:
    """Проверить запись датасета и вернуть активных игроков, победы, всего."""
    if not isinstance(record, dict):
        raise ValueError("Запись датасета должна быть словарём.")
    if "feature_schema_version" in record:
        version = record["feature_schema_version"]
        if version != FEATURE_SCHEMA_VERSION:
            raise ValueError(
                f"Запись {record.get('position_id')}: версия схемы признаков "
                f"{version!r} не совпадает с {FEATURE_SCHEMA_VERSION}."
            )
    players = record.get("players")
    if not isinstance(players, list) or not players:
        raise ValueError("В записи отсутствует список игроков.")

    features_list: list[tuple[float, ...]] = []
    wins_list: list[int] = []
    active_count = 0
    for index, player in enumerate(players):
        if not isinstance(player, dict):
            raise ValueError(f"Игрок {index} должен быть объектом.")
        wins = player.get("wins", 0)
        if isinstance(wins, bool) or not isinstance(wins, int) or wins < 0:
            raise ValueError(f"Некорректное число побед у игрока {index}.")
        active = player.get("active", player.get("features") is not None)
        if not isinstance(active, bool):
            raise ValueError(f"Флаг active игрока {index} должен быть bool.")
        if active:
            features = player.get("features")
            if features is None:
                raise ValueError(
                    f"У активного игрока {index} отсутствует вектор признаков."
                )
            features_list.append(_validate_feature_vector(features, index))
            wins_list.append(wins)
            active_count += 1
        elif wins != 0:
            raise ValueError("У выбывшего игрока не может быть побед.")

    if not features_list:
        raise ValueError("В записи нет активных игроков.")
    declared_active = record.get("active_player_count")
    if declared_active is not None and declared_active != active_count:
        raise ValueError(
            "active_player_count не совпадает с числом активных игроков."
        )
    total = record.get("total_continuations")
    if isinstance(total, bool) or not isinstance(total, int) or total < 1:
        raise ValueError("total_continuations должен быть положительным целым.")
    if sum(wins_list) != total:
        raise ValueError(
            "Сумма побед активных игроков не совпадает с total_continuations."
        )
    return features_list, wins_list, total


def _validate_feature_vector(
    features: Any,
    player_index: int,
) -> tuple[float, ...]:
    if isinstance(features, (str, bytes)) or not isinstance(features, Iterable):
        raise ValueError(f"Признаки игрока {player_index} должны быть списком.")
    values = list(features)
    if len(values) != FEATURE_COUNT:
        raise ValueError(
            f"Игрок {player_index}: ожидается {FEATURE_COUNT} признаков, "
            f"получено {len(values)}."
        )
    result: list[float] = []
    for feature_index, value in enumerate(values):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(
                f"Игрок {player_index}, признак {feature_index}: "
                "ожидается число."
            )
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(
                f"Игрок {player_index}, признак {feature_index}: "
                "значение не конечно."
            )
        result.append(number)
    return tuple(result)


def _group_key(record: dict) -> str:
    source_game_id = record.get("source_game_id")
    if source_game_id is None or source_game_id == "":
        source_game_id = record.get("position_id")
    if source_game_id is None or source_game_id == "":
        raise ValueError(
            "Для разделения нужен source_game_id или position_id записи."
        )
    return str(source_game_id)


def split_records(
    records: Iterable[dict],
    *,
    test_fraction: float = DEFAULT_TEST_FRACTION,
    seed: int = DEFAULT_SPLIT_SEED,
) -> tuple[list[dict], list[dict]]:
    """Детерминированно разделить записи на train/test по исходным партиям.

    Все записи с одинаковым ``source_game_id`` (при отсутствии — с одинаковым
    ``position_id``) попадают в одну часть. Возвращаются списки в исходном
    порядке записей.
    """
    if (isinstance(test_fraction, bool)
            or not isinstance(test_fraction, (int, float))
            or not math.isfinite(float(test_fraction))
            or not 0.0 < float(test_fraction) < 1.0):
        raise ValueError("test_fraction должен быть числом между 0 и 1.")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed должен быть целым числом.")
    items = list(records)
    if not items:
        return [], []

    groups: dict[str, int] = {}
    keys: list[str] = []
    for record in items:
        key = _group_key(record)
        keys.append(key)
        groups[key] = groups.get(key, 0) + 1

    ordered_keys = sorted(groups)
    Random(seed).shuffle(ordered_keys)
    group_count = len(ordered_keys)
    test_count = int(round(group_count * float(test_fraction)))
    if group_count >= 2:
        test_count = max(1, min(group_count - 1, test_count))
    else:
        test_count = 0
    test_keys = set(ordered_keys[:test_count])

    train: list[dict] = []
    test: list[dict] = []
    for key, record in zip(keys, items):
        if key in test_keys:
            test.append(record)
        else:
            train.append(record)
    return train, test


def compute_normalization(
    records: Iterable[dict],
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Средние и стандартные отклонения признаков активных игроков.

    Стандартное отклонение — генеральное (ddof=0) по всем строкам активных
    игроков. Для постоянного на обучающей выборке признака масштаб равен 1.
    """
    rows: list[list[float]] = []
    for record in records:
        features_list, _, _ = _record_data(record)
        rows.extend(list(features) for features in features_list)
    if not rows:
        raise ValueError("Нельзя вычислить нормализацию по пустой выборке.")
    array = np.asarray(rows, dtype=np.float64)
    mean = array.mean(axis=0)
    std = array.std(axis=0)
    std = np.where(std < CONSTANT_STD_EPSILON, 1.0, std)
    return (
        tuple(float(value) for value in mean),
        tuple(float(value) for value in std),
    )


def _training_arrays(
    records: Sequence[dict],
    mean: Sequence[float],
    std: Sequence[float],
) -> dict[str, Any]:
    extracted = [_record_data(record) for record in records]
    if not extracted:
        raise ValueError("Обучающая выборка пуста.")
    max_active = max(len(item[0]) for item in extracted)
    positions = len(extracted)
    raw = np.zeros((positions, max_active, FEATURE_COUNT), dtype=np.float64)
    wins = np.zeros((positions, max_active), dtype=np.float64)
    mask = np.zeros((positions, max_active), dtype=bool)
    totals = np.empty(positions, dtype=np.float64)
    for index, (features_list, wins_list, total) in enumerate(extracted):
        for player_index, (features, player_wins) in enumerate(
            zip(features_list, wins_list)
        ):
            raw[index, player_index] = features
            wins[index, player_index] = player_wins
            mask[index, player_index] = True
        totals[index] = total

    mean_array = np.asarray(mean, dtype=np.float64)
    std_array = np.asarray(std, dtype=np.float64)
    if mean_array.shape != (FEATURE_COUNT,) or std_array.shape != (FEATURE_COUNT,):
        raise ValueError("Неверная длина параметров нормализации.")
    if (not np.all(np.isfinite(mean_array))
            or not np.all(np.isfinite(std_array))
            or np.any(std_array <= 0.0)):
        raise ValueError("Некорректные параметры нормализации.")
    normalized = (raw - mean_array) / std_array
    normalized = np.where(mask[:, :, None], normalized, 0.0)
    return {
        "features": normalized,
        "wins": wins,
        "mask": mask,
        "totals": totals,
        "positions": positions,
        "active_players": int(mask.sum()),
        "continuations": int(totals.sum()),
    }


def fit_softmax(
    records: Iterable[dict],
    *,
    max_iter: int = DEFAULT_MAX_ITER,
    gtol: float = DEFAULT_GTOL,
    ftol: float = DEFAULT_FTOL,
    model_version: str | None = None,
) -> SoftmaxModel:
    """Обучить Softmax-модель на записях без L2-регуляризации."""
    if isinstance(max_iter, bool) or not isinstance(max_iter, int) or max_iter < 1:
        raise ValueError("max_iter должен быть положительным целым.")
    for name, value in (("gtol", gtol), ("ftol", ftol)):
        if (isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) <= 0.0):
            raise ValueError(f"{name} должен быть положительным числом.")
    recs = list(records)
    if not recs:
        raise ValueError("Нельзя обучить модель на пустой выборке.")

    mean, std = compute_normalization(recs)
    data = _training_arrays(recs, mean, std)
    features = data["features"]
    wins = data["wins"]
    mask = data["mask"]
    totals = data["totals"]
    total_continuations = float(data["continuations"])

    def objective(weights: np.ndarray) -> tuple[float, np.ndarray]:
        scores = features @ weights
        masked_scores = np.where(mask, scores, -np.inf)
        row_peak = np.max(masked_scores, axis=1, keepdims=True)
        shifted = np.where(mask, scores - row_peak, 0.0)
        exponentials = np.exp(shifted)
        exponentials = np.where(mask, exponentials, 0.0)
        denominator = exponentials.sum(axis=1, keepdims=True)
        log_probabilities = np.where(
            mask, shifted - np.log(denominator), 0.0,
        )
        loss = -float(np.sum(wins * log_probabilities)) / total_continuations
        probabilities = exponentials / denominator
        score_gradient = (
            (totals[:, None] * probabilities - wins) * mask
            / total_continuations
        )
        gradient = np.einsum(
            "nm,nmf->f", score_gradient, features,
        )
        if not math.isfinite(loss) or not np.all(np.isfinite(gradient)):
            raise FloatingPointError("Потеря или градиент модели не конечны.")
        return loss, gradient

    initial = np.zeros(FEATURE_COUNT, dtype=np.float64)
    result = minimize(
        objective,
        initial,
        method="L-BFGS-B",
        jac=True,
        options={
            "maxiter": max_iter,
            "gtol": float(gtol),
            "ftol": float(ftol),
            "maxls": 50,
        },
    )
    weights = np.asarray(result.x, dtype=np.float64)
    if weights.shape != (FEATURE_COUNT,) or not np.all(np.isfinite(weights)):
        raise RuntimeError("Оптимизация вернула некорректные веса модели.")
    final_loss, final_gradient = objective(weights)
    fit_metadata: dict[str, Any] = {
        "optimizer": "L-BFGS-B",
        "optimizer_library": "scipy.optimize.minimize",
        "objective": "cross_entropy_per_accounted_continuation",
        "regularization_l2": 0.0,
        "iterations": int(result.nit),
        "function_evaluations": int(result.nfev),
        "converged": bool(result.success),
        "message": str(result.message),
        "final_loss": float(final_loss),
        "final_gradient_max_abs": float(np.max(np.abs(final_gradient))),
        "max_iter": int(max_iter),
        "gtol": float(gtol),
        "ftol": float(ftol),
        "train_positions": int(data["positions"]),
        "train_active_players": int(data["active_players"]),
        "train_continuations": int(data["continuations"]),
        "normalization_method": "zscore",
        "normalization_std_ddof": 0,
        "constant_std_epsilon": CONSTANT_STD_EPSILON,
    }
    metadata: dict[str, Any] = {"fit": fit_metadata}
    if model_version is not None:
        metadata["model_version"] = model_version
    return SoftmaxModel(
        weights=tuple(float(value) for value in weights),
        mean=mean,
        std=std,
        metadata=metadata,
    )


def evaluate_records(model: SoftmaxModel, records: Iterable[dict]) -> dict[str, Any]:
    """Посчитать суммарную и среднюю кросс-энтропию на записях датасета."""
    items = list(records)
    if not items:
        return {
            "positions": 0,
            "active_players": 0,
            "continuations": 0,
            "cross_entropy": None,
        }
    total_loss = 0.0
    active_players = 0
    continuations = 0
    for record in items:
        features_list, wins_list, total = _record_data(record)
        log_probabilities = model.log_probabilities(features_list)
        if len(log_probabilities) != len(wins_list):
            raise RuntimeError("Число вероятностей не совпало с числом игроков.")
        for wins, log_probability in zip(wins_list, log_probabilities):
            if wins:
                total_loss -= wins * log_probability
        active_players += len(features_list)
        continuations += total
    return {
        "positions": len(items),
        "active_players": active_players,
        "continuations": continuations,
        "cross_entropy": total_loss / continuations,
    }


def train_model(
    records: Iterable[dict],
    *,
    test_fraction: float = DEFAULT_TEST_FRACTION,
    split_seed: int = DEFAULT_SPLIT_SEED,
    max_iter: int = DEFAULT_MAX_ITER,
    gtol: float = DEFAULT_GTOL,
    ftol: float = DEFAULT_FTOL,
    model_version: str | None = None,
) -> tuple[SoftmaxModel, dict[str, Any]]:
    """Разделить датасет, обучить модель и посчитать метрики train/test."""
    items = list(records)
    if not items:
        raise ValueError("Датасет пуст.")
    train_records, test_records = split_records(
        items, test_fraction=test_fraction, seed=split_seed,
    )
    if not train_records:
        raise ValueError("Обучающая выборка пуста.")
    model = fit_softmax(
        train_records,
        max_iter=max_iter,
        gtol=gtol,
        ftol=ftol,
        model_version=model_version,
    )
    train_metrics = evaluate_records(model, train_records)
    test_metrics = evaluate_records(model, test_records)

    train_groups = {_group_key(record) for record in train_records}
    test_groups = {_group_key(record) for record in test_records}
    overlap = train_groups & test_groups
    if overlap:
        raise RuntimeError("Исходные партии попали одновременно в train и test.")
    split_metadata = {
        "requested_test_fraction": float(test_fraction),
        "split_seed": int(split_seed),
        "train_positions": len(train_records),
        "test_positions": len(test_records),
        "train_source_games": len(train_groups),
        "test_source_games": len(test_groups),
        "test_group_fraction": (
            len(test_groups) / (len(train_groups) + len(test_groups))
        ),
    }
    metadata = dict(model.metadata)
    metadata["split"] = split_metadata
    metadata["metrics"] = {
        "train": train_metrics,
        "test": test_metrics,
    }
    if model_version is not None:
        metadata["model_version"] = model_version
    model = replace(model, metadata=metadata)

    summary: dict[str, Any] = {
        "model_version": model_version,
        "fit": model.metadata["fit"],
        "split": split_metadata,
        "metrics": {
            "train": train_metrics,
            "test": test_metrics,
        },
    }
    return model, summary


def _build_arg_parser() -> argparse.ArgumentParser:
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Обучение Softmax-модели ML-бота по JSONL-датасету.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=root / "data" / "dataset.jsonl",
        help="Путь к JSONL-файлу обучающего датасета.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=root / "data" / "model.json",
        help="Путь к сохраняемому JSON-файлу модели.",
    )
    parser.add_argument("--test-fraction", type=float,
                        default=DEFAULT_TEST_FRACTION)
    parser.add_argument("--split-seed", type=int, default=DEFAULT_SPLIT_SEED)
    parser.add_argument("--max-iter", type=int, default=DEFAULT_MAX_ITER)
    parser.add_argument("--gtol", type=float, default=DEFAULT_GTOL)
    parser.add_argument("--ftol", type=float, default=DEFAULT_FTOL)
    parser.add_argument("--model-version", type=str, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    records = load_records(args.dataset)
    model, summary = train_model(
        records,
        test_fraction=args.test_fraction,
        split_seed=args.split_seed,
        max_iter=args.max_iter,
        gtol=args.gtol,
        ftol=args.ftol,
        model_version=args.model_version,
    )
    model.save(args.output)
    output_summary = {
        "dataset": str(args.dataset),
        "output": str(args.output),
        "model_version": args.model_version,
        "fit": summary["fit"],
        "split": summary["split"],
        "metrics": summary["metrics"],
        "weights": list(model.weights),
        "normalization": {
            "mean": list(model.mean),
            "std": list(model.std),
        },
    }
    print(json.dumps(output_summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
