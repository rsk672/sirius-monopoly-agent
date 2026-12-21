"""Один вызов decide — одно решение. Историю запросов создаём внутри функции."""

from warnings import warn


def decide(view: dict, use_tools: bool = False) -> dict | None:
    """Вернуть {"type": "buy"}, {"type": "auction"} или None при ошибке."""
    # TODO: передать view в OpenRouter и разобрать ответ модели.
    # TODO: при use_tools=True добавить TOOL и вызов rent_risk(view) из tool.py.
    warn("Каркас без LLM. Покупки пока переданы SmartBot.")
    return None
