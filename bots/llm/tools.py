"""Доступные модели расчёты по публичному снимку. Инструменты не меняют игру."""

import json

from bots.llm.diagnostics import ModelError
from engine import BOARD, GROUPS


def _tool(name, description, properties=None, required=()):
    return {
        "type": "function",
        "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties or {},
                           "required": list(required), "additionalProperties": False},
        },
    }


TOOLS = [
    _tool("rent_risk", "How many of 36 dice outcomes leave too little cash for street rent after buying?"),
    _tool("calculate_roi", "Compare all legal builds by extra rent per visit, cost and visits to break even."),
    _tool("analyze_opponent", "Check an active rival's assets, completed districts and missing lots.",
          {"player_id": {"type": "integer", "description": "Rival ID from rival_cash."}}, ["player_id"]),
    _tool("evaluate_trade", "Check an offer, sale, acceptance or counter for cash, value and set completion.",
          {"choice": {"type": "integer", "description": "Trade option number, not lot ID."},
           "price": {"type": "integer", "description": "Required for counter, optional for offer/sell."}},
          ["choice"]),
    _tool("liquidity_forecast", "Direct next-roll cash needs incl. jail, taxes, rent and start bonus. Cards and extra moves excluded; spend defaults to the lot price when buying, else zero.",
          {"spend": {"type": "integer", "minimum": 0}}),
    _tool("acquisition_outlook", "Set completion, first-house budget and incremental rent across one direct roll per rival, before building. Cards, extra moves and insolvency excluded. For offers choose the menu index; uses default price.",
          {"choice": {"type": "integer", "minimum": 0}}),
    _tool("get_board_state", "Get all tiles, ownership, buildings, mortgages, rent and player positions."),
]


def available_tools(view):
    """Отправляем только те схемы, которые полезны для текущего решения."""
    names = {"analyze_opponent", "get_board_state"}
    if view["phase"] == "buy":
        names.add("rent_risk")
    kinds = {option["type"] for option in view.get("options", {}).values()}
    if view.get("extended_tools"):
        if view["phase"] == "buy" or kinds.intersection({"build", "redeem", "offer"}):
            names.add("liquidity_forecast")
        if view["phase"] == "buy" or "offer" in kinds:
            names.add("acquisition_outlook")
    if "build" in kinds:
        names.add("calculate_roi")
    if kinds.intersection({"offer", "sell", "accept", "counter"}):
        names.add("evaluate_trade")
    return [tool for tool in TOOLS if tool["function"]["name"] in names]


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


def _direct_landing(view, player, a, b):
    """Публичное движение: без карт, добровольного выхода и продолжения дубля."""
    jail = player.get("jail", 0)
    if jail > 1 and a != b:
        return None, 0, 0
    if not jail and player["id"] == view.get("active") and view.get("doubles", 0) >= 2 and a == b:
        return None, 0, 0
    fee = 50 if jail == 1 and a != b else 0
    end = player["pos"] + a + b
    size = len(BOARD)
    return end % size, (view.get("start_bonus", 200) if end >= size else 0), fee


def liquidity_forecast(view, spend=None):
    """Сколько денег нужно до и после следующего броска, без продажи активов."""
    player = next(p for p in view["players"] if p["id"] == view["me"])
    if spend is None:
        spend = view["lot"]["price"] if view["phase"] == "buy" else 0
    if type(spend) is not int or spend < 0:
        raise ModelError("Сумма расхода должна быть целым числом от нуля.")
    after, reserve = player["cash"] - spend, view.get("reserve", 0)
    assets = _properties(view)
    util_n = {}
    for prop in view["other_properties"]:
        if BOARD[prop["id"]].kind == "utility":
            util_n[prop["owner"]] = 1 + util_n.get(prop["owner"], 0)
    needs, final_cash, cards = [], [], 0
    for a in range(1, 7):
        for b in range(1, 7):
            lot, bonus, fee = _direct_landing(view, player, a, b)
            cost = 0
            if lot is not None:
                tile, prop = BOARD[lot], assets.get(lot)
                if tile.kind == "tax":
                    cost = tile.price
                elif tile.kind in ("chance", "chest"):
                    cards += 1
                elif prop and prop["owner"] != player["id"] and not prop.get("mortgaged"):
                    cost = ((10 if util_n[prop["owner"]] == 2 else 4) * (a + b)
                            if tile.kind == "utility" else prop["rent"])
            # Последний штраф за выход платится ДО движения и выплаты за старт.
            needs.append(max(fee, fee + cost - bonus))
            final_cash.append(after - fee + bonus - cost)
    needs.sort()
    return {"cash_after_spend": after, "reserve_margin": after - reserve,
            "shortfall_rolls": sum(n > after for n in needs),
            "below_reserve_rolls": sum(cash < reserve for cash in final_cash),
            "p90_cash_needed": needs[32], "max_cash_needed": needs[-1],
            "card_outcomes_unpriced": cards, "total_rolls": 36}


def acquisition_outlook(view, choice=None):
    """Эффект покупки до стройки: собственная рента и развитие всей группы."""
    if choice is None and view["phase"] == "buy":
        lot, price = view["lot"]["id"], view["lot"]["price"]
    else:
        opt = view.get("options", {}).get(choice)
        if not opt or opt["type"] != "offer":
            raise ModelError("Для покупки у соперника нужен номер варианта offer.")
        lot, price = opt["lot"], opt["default_price"]
    tile = BOARD[lot]
    if tile.kind not in ("lot", "station", "utility"):
        raise ModelError("Выбранная клетка не продаётся.")
    group = (GROUPS[tile.group] if tile.kind == "lot" else
             tuple(i for i, t in enumerate(BOARD) if t.kind == tile.kind))
    assets, me = _properties(view), view["me"]
    mine = {i for i in group if assets.get(i, {}).get("owner") == me}
    if lot in mine:
        raise ModelError("Участок уже принадлежит покупателю.")
    acquired = mine | {lot}
    bankrupt = {p["id"] for p in view["players"] if p["out"]}
    rivals = [p for p in view["players"] if p["id"] != me and p["id"] not in bankrupt]
    completes = len(acquired) == len(group)
    block = [p["id"] for p in rivals if len(group) > 1 and
             all(assets.get(i, {}).get("owner") == p["id"] for i in group if i != lot)
             and assets.get(lot, {}).get("owner") != p["id"]]
    is_mortgaged = assets.get(lot, {}).get("mortgaged", False)
    cash = next(p["cash"] for p in view["players"] if p["id"] == me)
    after = cash - price - (tile.interest if is_mortgaged else 0)
    can_develop = (tile.kind == "lot" and completes and not any(
        assets.get(i, {}).get("mortgaged", False) for i in group))
    first_house = min(BOARD[i].build for i in group) if can_develop else None

    def rent_for(lots, i, dice):
        if i not in lots or assets.get(i, {}).get("mortgaged"):
            return 0
        if tile.kind == "station":
            return (25, 50, 100, 200)[len(lots) - 1]
        if tile.kind == "utility":
            return (10 if len(lots) == 2 else 4) * dice
        level = assets.get(i, {}).get("level", 0)
        if len(lots) == len(group):
            return BOARD[i].rents[level] if level else 2 * BOARD[i].base
        return BOARD[i].base

    gain = 0
    for p in rivals:
        for a in range(1, 7):
            for b in range(1, 7):
                i, _, _ = _direct_landing(view, p, a, b)
                if i in acquired:
                    gain += rent_for(acquired, i, a + b) - rent_for(mine, i, a + b)
    return {"lot": lot, "price": price, "cash_after_price_and_interest": after,
            "mine_after": len(acquired), "set_size": len(group), "completes_set": completes,
            "blocks_rival_set": block, "can_build_after_acquisition": bool(
                can_develop and view.get("stock", {}).get("houses", 0) > 0 and after >= first_house),
            "first_house_cost": first_house,
            "first_house_keeps_reserve": bool(can_develop and view.get("stock", {}).get("houses", 0) > 0
                                             and after - first_house >= view.get("reserve", 0)),
            "expected_added_rent_next_rival_rolls": round(gain / 36, 2)}


def calculate_roi(view):
    """Сколько платных попаданий окупят стройку при неизменной ренте."""
    builds = []
    for choice, option in view["options"].items():
        if option["type"] != "build":
            continue
        cost = option["cost"]
        gain = option["next_rent"] - option["rent"]
        cash = view["cash"] - cost
        builds.append({
            "choice": choice, "lot": option["lot"], "cost": cost, "rent_gain": gain,
            "gain_pct_per_visit": 100 * gain // cost if cost else None,
            "visits_to_break_even": (cost + gain - 1) // gain if gain > 0 else None,
            "cash_after": cash, "keeps_reserve": cash >= view["reserve"],
        })
    return {"builds": builds}


def _properties(view):
    return {p["id"]: p for p in view["owned_streets"] + view["other_properties"]}


def analyze_opponent(view, player_id):
    """Номер места берём только из списка действующих соперников."""
    player = next((p for p in view["players"] if p["id"] == player_id and not p["out"]), None)
    if player is None or player_id == view["me"]:
        raise ModelError("Нужен номер активного соперника.")
    owned = {i: p for i, p in _properties(view).items() if p["owner"] == player_id}
    complete, missing = [], []
    for group, lots in GROUPS.items():
        remaining = [i for i in lots if i not in owned]
        if not remaining:
            complete.append(group)
        elif len(remaining) == 1:
            missing.append(remaining[0])
    return {
        "id": player_id, "cash": player["cash"], "worth": player["worth"], "pos": player["pos"],
        "lots": sorted(owned), "districts": complete, "one_lot_missing": missing,
        "mortgaged": [i for i, p in owned.items() if p["mortgaged"]],
        "max_rent": max((p["rent"] for p in owned.values()), default=0),
    }


def evaluate_trade(view, choice, price=None):
    """Сравниваем цену с номиналом за вычетом залога и процентов для покупателя."""
    option = view["options"].get(choice)
    if not option or option["type"] not in ("offer", "sell", "accept", "counter"):
        raise ModelError("Для evaluate_trade нужен номер варианта сделки.")
    kind = option["type"]
    if kind in ("accept", "counter"):
        lot = view["trade"]
        buyer, seller = lot["buyer"], lot["seller"]
    else:
        lot = option
        buyer = option.get("buyer", view["me"])
        seller = _properties(view)[lot["lot"]]["owner"]

    if kind == "accept":
        if price is not None:
            raise ModelError("При согласии цена сделки уже задана.")
        price = lot["price"]
    else:
        if price is None:
            price = option.get("default_price")
        low, high = option["price_range"]
        if type(price) is not int or not low <= price <= high:
            raise ModelError(f"Для оценки сделки нужна целая цена от {low} до {high}.")

    owners = lot["set_owners"]
    buying = buyer == view["me"]
    interest = lot.get("interest", 0)
    equity = lot["value"] - lot.get("mortgage", 0)
    cash = view["cash"] - price - interest if buying else view["cash"] + price
    return {
        "choice": choice, "lot": lot["lot"], "buyer": buyer, "seller": seller, "price": price,
        "interest": interest, "my_cash_after": cash, "keeps_reserve": cash >= view["reserve"],
        "my_value_gain": equity - price - interest if buying else price - equity,
        "buyer_completes_set": owners.count(buyer) == len(owners) - 1,
        "seller_breaks_set": owners.count(seller) == len(owners),
    }


def get_board_state(view):
    """Компактная таблица всех клеток. Не включаем историю, имена и состояние генераторов."""
    properties = _properties(view)
    tiles = []
    for i, tile in enumerate(BOARD):
        asset = properties.get(i, {})
        tiles.append([i, tile.kind, tile.group, tile.price, asset.get("owner", -1),
                      asset.get("level", 0), int(asset.get("mortgaged", False)), asset.get("rent", 0)])
    return {
        "round": view["round"], "phase": view["phase"], "me": view["me"],
        "players": [{k: p[k] for k in ("id", "pos", "cash", "worth", "jail", "out")} for p in view["players"]],
        "active": view["active"], "stock": view["stock"], "dice": view["dice"],
        "columns": ["id", "kind", "group", "price", "owner", "level", "mortgaged", "rent"],
        "tiles": tiles,
    }


_HANDLERS = {
    "rent_risk": rent_risk,
    "liquidity_forecast": liquidity_forecast,
    "acquisition_outlook": acquisition_outlook,
    "calculate_roi": calculate_roi,
    "analyze_opponent": analyze_opponent,
    "evaluate_trade": evaluate_trade,
    "get_board_state": get_board_state,
}


def tool_results(calls, tools, view):
    """Проверяем запросы модели по предложенным схемам и возвращаем результаты одним пакетом."""
    if not tools:
        raise ModelError("В этом запросе вызов инструментов отключён.")
    allowed = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
    if not isinstance(calls, list) or not 1 <= len(calls) <= len(tools):
        raise ModelError("Недопустимое количество вызовов инструментов.")
    results, names, ids = [], [], set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            raise ModelError("Ожидался вызов функции.")
        function = call.get("function")
        name = function.get("name") if isinstance(function, dict) else None
        if not isinstance(name, str) or name not in allowed or name in names:
            raise ModelError("Модель запросила недоступный или повторный инструмент.")
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id or call_id in ids:
            raise ModelError("У вызова инструмента нет уникального идентификатора.")
        try:
            args = json.loads(function.get("arguments"))
        except (ValueError, TypeError, RecursionError) as error:
            raise ModelError(f"Аргументы {name} не являются JSON.") from error
        schema = allowed[name]
        if (not isinstance(args, dict) or not args.keys() <= schema["properties"].keys()
                or not args.keys() >= set(schema["required"])
                or any(type(v) is not int or v < 0 for v in args.values())):
            raise ModelError(f"Проверь целочисленные аргументы инструмента {name}.")
        result = _HANDLERS[name](view, **args)
        names.append(name)
        ids.add(call_id)
        results.append({"role": "tool", "tool_call_id": call_id,
                        "content": json.dumps(result, separators=(",", ":"))})
    return names, results
