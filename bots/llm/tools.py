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
    me = next(p for p in view["players"] if p["id"] == view["me"])
    cash = me["cash"] - view["lot"]["price"]
    rents = {s["id"]: s["rent"] for s in view["owned_streets"]
             if s["owner"] != me["id"] and not s.get("mortgaged")}
    size = view["board_size"]
    bad_rolls = 0
    # Считаем пары, а не суммы. Например, семёрка выпадает шестью способами.
    for first in range(1, 7):
        for second in range(1, 7):
            destination = me["pos"] + first + second
            bonus = view.get("start_bonus", 0) if destination >= size else 0
            if rents.get(destination % size, 0) > cash + bonus:
                bad_rolls += 1
    return {"cash_after_buy": cash, "bad_rolls": bad_rolls, "total_rolls": 36}


def purchase_summary(view: dict, use_tools: bool = False) -> dict:
    """Сводка для модели. Полное поле остаётся у локальных функций."""
    lot = view["lot"]
    me = view["me"]
    if lot["kind"] == "lot":
        group = [s for s in view["owned_streets"] if s["group"] == lot["group"]]
    else:
        group = [s for s in view["other_properties"] if s["kind"] == lot["kind"]]

    players = [p for p in view["players"] if not p["out"]]
    cash = next(p["cash"] for p in players if p["id"] == me)
    summary = {
        "round": view["round"],
        "kind": lot["kind"],
        "price": lot["price"],
        "cash_after": cash - lot["price"],
        "mine_in_set": sum(s["owner"] == me for s in group),
        "rival_max_in_set": max((sum(s["owner"] == p["id"] for s in group)
                                 for p in players if p["id"] != me), default=0),
        "rival_cash": [p["cash"] for p in players if p["id"] != me],
    }
    if "reserve" in view:
        summary["reserve"] = view["reserve"]
    if lot["group_lots"]:
        summary.update(set_size=len(lot["group_lots"]), rent=lot["base_rent"], house=lot["build_cost"])
    if not use_tools:
        summary["bad_rolls"] = rent_risk(view)["bad_rolls"]
    return summary
