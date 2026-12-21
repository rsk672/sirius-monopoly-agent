"""Инструменты получают те же публичные данные, что и агент."""

TOOL = {
    "type": "function",
    "function": {
        "name": "rent_risk",
        "description": "Для скольких из 36 бросков после покупки не хватит денег на аренду чужой улицы?",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}


def rent_risk(view: dict) -> dict:
    """Вернуть cash_after_buy, bad_rolls и total_rolls."""
    # TODO: перебрать пары кубиков. Для position.json ожидаем 40, 6 и 36.
    raise NotImplementedError("Нужно реализовать расчёт риска аренды.")
