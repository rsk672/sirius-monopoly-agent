"""Ситуационные инструменты. Получают снимок, а не изменяемый объект Game."""

import json
from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm.state import board


def _rent(s, i, dice):
    owner = s["owners"][i]
    if owner < 0 or s["mortgaged"][i]:
        return 0
    t = BOARD[i]
    if i in STATIONS:
        return (25, 50, 100, 200)[sum(s["owners"][j] == owner for j in STATIONS) - 1]
    if i in UTILITIES:
        return dice * (10 if all(s["owners"][j] == owner for j in UTILITIES) else 4)
    if t.kind == "lot" and all(s["owners"][j] == owner for j in GROUPS[t.group]):
        return t.rents[s["levels"][i]] if s["levels"][i] else 2 * t.base
    return t.base


def _risk(s, cash):
    p = s["players"][s["me"]]
    needs = []
    for a in range(1, 7):
        for b in range(1, 7):
            if (p["jail"] > 1 and a != b) or (
                not p["jail"] and s["active"] == p["id"] and s["doubles"] >= 2 and a == b
            ):
                needs.append(0)
                continue
            fee = 50 if p["jail"] == 1 and a != b else 0
            pos = p["pos"] + a + b
            i = pos % len(BOARD)
            due = (
                BOARD[i].price
                if BOARD[i].kind == "tax"
                else (_rent(s, i, a + b) if s["owners"][i] != p["id"] else 0)
            )
            needs.append(max(fee, fee + due - (200 if pos >= len(BOARD) else 0)))
    return {"insufficient_out_of_36": sum(x > cash for x in needs), "max_needed": max(needs)}


DESCRIPTIONS = {
    "estimate_risk": (
        "Рассчитать, при скольких из 36 следующих бросков не хватит указанной суммы на аренду, налог или выход из тюрьмы. Без карт и последующих дублей.",
        {"cash": "Проверяемая сумма наличных после действия."},
    ),
    "analyze_opponent": (
        "Вернуть активы, залоги, полные районы и наличные действующего соперника.",
        {"player": "Номер соперника."},
    ),
    "evaluate_trade": (
        "Вернуть деньги обеих сторон после сделки и изменение владения районом; для залога указывается отдельный обязательный процент.",
        {
            "id": "Идентификатор offer, sell, counter или accept из меню.",
            "price": "Проверяемая цена; для accept должна совпасть с ценой сделки.",
        },
    ),
    "calculate_roi": (
        "Сравнить разрешённые стройки: стоимость, прирост ренты за посещение, число оплаченных посещений до окупаемости.",
        {},
    ),
    "get_board_state": (
        "Вернуть подробные публичные данные всех клеток, владельцев, залогов и построек.",
        {},
    ),
    "get_trade_history": (
        "Вернуть последние публичные предложения, встречные цены и ответы между вами и выбранным действующим соперником.",
        {"player": "Номер соперника."},
    ),
}


def schemas(s, options):
    kinds = {o["action"] for o in options}
    names = {"get_board_state", "analyze_opponent"}
    if kinds & {
        "buy",
        "limit",
        "build",
        "redeem",
        "offer",
        "sell",
        "accept",
        "counter",
        "mortgage",
        "bail",
    }:
        names.add("estimate_risk")
    if kinds & {"offer", "sell", "accept", "counter"}:
        names.update(("evaluate_trade", "get_trade_history"))
    if "build" in kinds:
        names.add("calculate_roi")
    return [
        {
            "type": "function",
            "function": {
                "name": n,
                "description": DESCRIPTIONS[n][0],
                "parameters": {
                    "type": "object",
                    "properties": {
                        k: {"type": "integer", "minimum": 0, "description": v}
                        for k, v in DESCRIPTIONS[n][1].items()
                    },
                    "required": list(DESCRIPTIONS[n][1]),
                    "additionalProperties": False,
                },
            },
        }
        for n in DESCRIPTIONS
        if n in names
    ]


def run(name, args, s, options, history):
    if set(args) != set(DESCRIPTIONS[name][1]) or any(
        type(v) is not int or v < 0 for v in args.values()
    ):
        raise ValueError("Некорректные параметры инструмента.")
    if name == "estimate_risk":
        return _risk(s, args["cash"])
    if name == "get_board_state":
        return board(s)
    if name in ("get_trade_history", "analyze_opponent"):
        j = args["player"]
        if not (0 <= j < len(s["players"])) or j == s["me"] or s["players"][j]["out"]:
            raise ValueError("Требуется действующий соперник.")
        if name == "get_trade_history":
            return [d.copy() for d in history if {d["buyer"], d["seller"]} == {j, s["me"]}][-20:]
        lots = [i for i, v in enumerate(s["owners"]) if v == j]
        return dict(
            player=j,
            cash=s["players"][j]["cash"],
            lots=lots,
            mortgaged=[i for i in lots if s["mortgaged"][i]],
            districts=[g for g, ids in GROUPS.items() if all(i in lots for i in ids)],
        )
    if name == "calculate_roi":
        result = []
        for o in options:
            if o["action"] != "build":
                continue
            i = o["lot"]
            gain = BOARD[i].rents[s["levels"][i] + 1] - _rent(s, i, 7)
            result.append(
                dict(
                    id=o["id"],
                    lot=i,
                    cost=o["cost"],
                    rent_gain=gain,
                    visits=(o["cost"] + gain - 1) // gain if gain > 0 else None,
                )
            )
        return result
    if name != "evaluate_trade" or args["id"] >= len(options):
        raise ValueError("Недоступный инструмент или вариант.")
    o = options[args["id"]]
    k = o["action"]
    price = args["price"]
    if k not in ("offer", "sell", "accept", "counter"):
        raise ValueError("Нужен вариант сделки.")
    if k in ("accept", "counter"):
        d = s["trade"]
        i, buyer, seller = d["lot"], d["from"], d["to"]
    else:
        i = o["lot"]
        buyer = o.get("buyer", s["me"])
        seller = s["owners"][i]
    if (
        k == "accept"
        and price != s["trade"]["price"]
        or k != "accept"
        and not o["price"][0] <= price <= o["price"][1]
    ):
        raise ValueError("Цена не соответствует варианту.")
    t = BOARD[i]
    group = GROUPS[t.group] if t.kind == "lot" else STATIONS if t.kind == "station" else UTILITIES
    return dict(
        lot=i,
        buyer=buyer,
        seller=seller,
        buyer_cash_after_price=s["players"][buyer]["cash"] - price,
        seller_cash_after_price=s["players"][seller]["cash"] + price,
        mortgage_interest=t.interest if s["mortgaged"][i] else 0,
        buyer_completes_set=all(s["owners"][j] == buyer for j in group if j != i),
        seller_loses_set=all(s["owners"][j] == seller for j in group),
    )


def execute(call, allowed, s, options, history):
    if (
        not isinstance(call, dict)
        or call.get("type") != "function"
        or not isinstance(call.get("id"), str)
        or not call["id"]
    ):
        raise ValueError("Неверный вызов инструмента.")
    f = call.get("function")
    if not isinstance(f, dict) or f.get("name") not in allowed:
        raise ValueError("Инструмент недоступен.")
    args = json.loads(f["arguments"])
    if not isinstance(args, dict):
        raise ValueError("Параметры должны быть объектом.")
    result = run(f["name"], args, s, options, history)
    return dict(
        role="tool",
        tool_call_id=call["id"],
        content=json.dumps(result, ensure_ascii=False, separators=(",", ":")),
    )
