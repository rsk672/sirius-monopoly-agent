"""Генерация и статистика обучающего датасета ML-бота.

Экспорт имён выполняется лениво, чтобы запуск
``python3 -m ml.dataset.generator`` не импортировал модуль генератора
повторно через пакет.
"""
from importlib import import_module

_EXPORTS = {
    "ENGINE_VERSION": "generator",
    "GenerationConfig": "generator",
    "PositionSlot": "generator",
    "build_slots": "generator",
    "create_source_game": "generator",
    "generate_dataset": "generator",
    "generate_position_record": "generator",
    "play_continuation": "generator",
    "snapshot_from_record": "generator",
    "dataset_stats": "stats",
    "load_records": "stats",
}

__all__ = list(_EXPORTS)


def __getattr__(name):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{module_name}"), name)
    globals()[name] = value
    return value
