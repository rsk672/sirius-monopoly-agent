"""Softmax-модель вероятностей победы игроков в «Монополии».

Модель — мультиномиальная логистическая регрессия без свободного члена:

    z_i = W^T * norm(X_i)
    P_i = exp(z_i) / sum_j exp(z_j)

Веса ``W`` и параметры нормализации общие для всех игроков, мест и размеров
стола. Нормализация — стандартизация каждого признака по обучающей выборке.
Модуль inference написан на стандартной библиотеке, чтобы его можно было
использовать в боте без дополнительных зависимостей.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

from ml.features import (
    FEATURE_COUNT,
    FEATURE_NAMES,
    FEATURE_SCHEMA_VERSION,
)

MODEL_TYPE = "softmax_multinomial_logistic"
MODEL_FORMAT_VERSION = 1
NORMALIZATION_METHOD = "zscore"


def _finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} должен быть числом.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} должен быть конечным числом.")
    return number


def _validate_features(features: Sequence[float], name: str = "features") -> tuple[float, ...]:
    if isinstance(features, (str, bytes)) or not isinstance(features, Iterable):
        raise ValueError(f"{name} должен быть последовательностью чисел.")
    values = tuple(features)
    if len(values) != FEATURE_COUNT:
        raise ValueError(
            f"{name}: ожидается {FEATURE_COUNT} признаков, получено {len(values)}."
        )
    return tuple(
        _finite_float(value, f"{name}[{index}]")
        for index, value in enumerate(values)
    )


def softmax(scores: Sequence[float]) -> tuple[float, ...]:
    """Численно устойчивое Softmax-преобразование оценок."""
    values = tuple(
        _finite_float(value, f"scores[{index}]")
        for index, value in enumerate(scores)
    )
    if not values:
        return ()
    peak = max(values)
    exponentials = [math.exp(value - peak) for value in values]
    total = sum(exponentials)
    # Хотя бы один элемент равен exp(0)=1, поэтому total > 0.
    return tuple(value / total for value in exponentials)


@dataclass(frozen=True)
class SoftmaxModel:
    """Общие веса линейной Softmax-модели и параметры нормализации."""

    weights: tuple[float, ...]
    mean: tuple[float, ...]
    std: tuple[float, ...]
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        weights = tuple(
            _finite_float(value, f"weights[{index}]")
            for index, value in enumerate(tuple(self.weights))
        )
        mean = tuple(
            _finite_float(value, f"mean[{index}]")
            for index, value in enumerate(tuple(self.mean))
        )
        std = tuple(
            _finite_float(value, f"std[{index}]")
            for index, value in enumerate(tuple(self.std))
        )
        if len(weights) != FEATURE_COUNT:
            raise ValueError(
                f"weights: ожидается {FEATURE_COUNT} коэффициентов, "
                f"получено {len(weights)}."
            )
        if len(mean) != FEATURE_COUNT or len(std) != FEATURE_COUNT:
            raise ValueError(
                f"Параметры нормализации должны иметь длину {FEATURE_COUNT}."
            )
        if any(value <= 0.0 for value in std):
            raise ValueError("std должен быть положительным для всех признаков.")
        if not isinstance(self.metadata, dict):
            raise ValueError("metadata должен быть словарём.")
        object.__setattr__(self, "weights", weights)
        object.__setattr__(self, "mean", mean)
        object.__setattr__(self, "std", std)
        object.__setattr__(self, "metadata", deepcopy(self.metadata))

    def normalize(self, features: Sequence[float]) -> tuple[float, ...]:
        """Нормализовать один вектор признаков."""
        values = _validate_features(features)
        return tuple(
            (value - mean) / scale
            for value, mean, scale in zip(values, self.mean, self.std)
        )

    def linear_score(self, features: Sequence[float]) -> float:
        """Линейная оценка z = W^T * norm(X) без свободного члена."""
        normalized = self.normalize(features)
        score = sum(
            weight * value
            for weight, value in zip(self.weights, normalized)
        )
        if not math.isfinite(score):
            raise ValueError("Линейная оценка модели не конечна.")
        return score

    def log_probabilities(
        self,
        player_features: Sequence[Sequence[float]],
    ) -> tuple[float, ...]:
        """Логарифмы вероятностей победы для списка игроков.

        Порядок результата совпадает с порядком переданных векторов.
        """
        scores = [
            self.linear_score(features)
            for features in player_features
        ]
        if not scores:
            return ()
        peak = max(scores)
        log_denominator = peak + math.log(
            sum(math.exp(score - peak) for score in scores)
        )
        return tuple(score - log_denominator for score in scores)

    def probabilities(
        self,
        player_features: Sequence[Sequence[float]],
    ) -> tuple[float, ...]:
        """Вероятности победы игроков; сумма равна единице."""
        log_probabilities = self.log_probabilities(player_features)
        if not log_probabilities:
            return ()
        values = [math.exp(value) for value in log_probabilities]
        total = sum(values)
        if total <= 0.0 or not math.isfinite(total):
            raise ValueError("Не удалось получить корректное распределение.")
        return tuple(value / total for value in values)

    def __call__(
        self,
        player_features: Sequence[Sequence[float]],
    ) -> tuple[float, ...]:
        return self.probabilities(player_features)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_type": MODEL_TYPE,
            "format_version": MODEL_FORMAT_VERSION,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "feature_count": FEATURE_COUNT,
            "feature_names": list(FEATURE_NAMES),
            "weights": list(self.weights),
            "normalization": {
                "method": NORMALIZATION_METHOD,
                "mean": list(self.mean),
                "std": list(self.std),
            },
            "metadata": deepcopy(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SoftmaxModel":
        if not isinstance(data, dict):
            raise ValueError("Описание модели должно быть JSON-объектом.")
        if data.get("model_type") != MODEL_TYPE:
            raise ValueError("Неизвестный тип модели.")
        if data.get("format_version") != MODEL_FORMAT_VERSION:
            raise ValueError("Неподдерживаемая версия формата модели.")
        feature_version = data.get("feature_schema_version")
        if feature_version != FEATURE_SCHEMA_VERSION:
            raise ValueError(
                "Версия схемы признаков модели не совпадает с текущей."
            )
        if data.get("feature_count") != FEATURE_COUNT:
            raise ValueError("Неверное число признаков в описании модели.")
        names = data.get("feature_names")
        if names is not None and list(names) != list(FEATURE_NAMES):
            raise ValueError("Порядок или состав признаков модели не совпадает.")
        normalization = data.get("normalization")
        if not isinstance(normalization, dict):
            raise ValueError("В модели отсутствуют параметры нормализации.")
        if normalization.get("method") != NORMALIZATION_METHOD:
            raise ValueError("Неизвестный метод нормализации модели.")
        weights = data.get("weights")
        mean = normalization.get("mean")
        std = normalization.get("std")
        if not all(isinstance(value, list) for value in (weights, mean, std)):
            raise ValueError("Веса и параметры нормализации должны быть списками.")
        metadata = data.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("metadata модели должен быть объектом.")
        return cls(
            weights=tuple(weights),
            mean=tuple(mean),
            std=tuple(std),
            metadata=metadata,
        )

    def save(self, path: str | Path) -> None:
        """Атомарно сохранить модель в JSON-файл."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            self.to_dict(), ensure_ascii=False, indent=2, sort_keys=True,
        ) + "\n"
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                file.write(payload)
            os.replace(temporary_path, path)
        except BaseException:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            raise

    @classmethod
    def load(cls, path: str | Path) -> "SoftmaxModel":
        with open(path, encoding="utf-8") as file:
            try:
                data = json.load(file)
            except json.JSONDecodeError as error:
                raise ValueError("Некорректный JSON модели.") from error
        return cls.from_dict(data)
