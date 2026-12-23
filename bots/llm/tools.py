"""Ситуационные инструменты. Получают снимок, а не изменяемый объект Game."""

import json
from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm.state import first_house_budget, resolve, sale_minimum, two_lot_options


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


MIN_CASH_RESERVE = 150
OPENING_PERCENT = 50


def cash_reserve(s):
    """На ближайший бросок без карт и повторных ходов, минимум 150."""
    return max(MIN_CASH_RESERVE, _risk(s, 0)["max_needed"])


def opening_limit(s):
    """Недорогая часть аукциона проходит без обращения к модели."""
    nominal = BOARD[s["auction"]["lot"]].price
    available = s["players"][s["me"]]["cash"] - cash_reserve(s)
    return max(0, min(nominal * OPENING_PERCENT // 100, available))


def _parameters(s, name, options):
    """Формируем схему на этом ходу. Не просим модель угадывать владельца участка."""
    if name == "compare_buildings":
        return {}
    if name == "evaluate_purchase":
        if s["phase"] == "auction":
            low, high = options["limit"]["amount"]
            price = dict(type="integer", minimum=low, maximum=high,
                         description=f"Твой возможный потолок от {low} до {high} включительно. "
                                     f"Для сравнения также посчитаю ставку {low}.")
        else:
            lot = s["players"][s["me"]]["pos"]
            price = dict(type="integer", enum=[BOARD[lot].price], description="Номинал участка.")
        return {"price": price}

    if s["phase"] == "reply":
        price = s["trade"]["price"]
        if "counter" in options:
            return {"price": dict(type="integer", minimum=price,
                                  description="Цена из предложения или более высокая встречная цена.")}
        return {"price": dict(type="integer", enum=[price], description="Цена из предложения.")}

    bids = options.get("offer", {}).get("price_by_lot", {})
    asks = options.get("sell", {}).get("max_price_by_lot_then_buyer", {})
    lots = sorted(set(bids) | set(asks))
    fields = {
        "lot": dict(type="integer", enum=lots, description="Чужой участок из offer для покупки или свой из sell для продажи."),
        "price": dict(type="integer", minimum=1, description="Цена сделки в пределах бюджета покупателя."),
    }
    # Схема общая для нескольких участков, но предыдущая цена у каждого своя.
    refused = {i: low - 1 for i, (low, _) in bids.items() if low > 1}
    if refused:
        prices = ", ".join(f"№{lot} — {price}" for lot, price in refused.items())
        fields["price"]["description"] += (
            f" Продавец уже отказался от этих цен за участки ({prices}). "
            "Для каждого из них проверяй только более высокую цену. Без новой выгоды выбери roll."
        )
    if len(lots) == 1 and bids:
        fields["price"]["minimum"] = bids[lots[0]][0]
    pairs = two_lot_options(s, options)
    if pairs:
        fields["next_lot"] = dict(type="integer", enum=sorted(i for p in pairs for i in p["lots"]),
                                  description="Только для пары из offer.pairs. Второй чужой участок той же улицы.")
        fields["next_price"] = dict(type="integer", minimum=1, description="Предполагаемая цена второго участка.")
    if any(len(buyers) > 1 for buyers in asks.values()):
        buyers = sorted({buyer for limits in asks.values() for buyer in limits})
        fields["player"] = dict(type="integer", enum=buyers,
                                description="Только при продаже своего участка нескольким возможным покупателям. Выбери одного.")
    return fields


def schemas(s, options):
    """Модель видит только инструменты для текущей фазы."""
    descriptions = {}
    if "buy" in options or "limit" in options:
        descriptions["evaluate_purchase"] = "Проверь цену покупки или потолок ставки до решения. Покажет остаток денег, риск платежей, сбор группы и блокировку соперника."
    if "offer" in options or "sell" in options or "accept" in options:
        descriptions["evaluate_trade"] = "Проверь конкретную сделку до предложения или согласия. Покажет твою роль, изменение капитала сторон, возможность строить и риск нехватки денег."
    if "build" in options:
        descriptions["compare_buildings"] = "Сравни прирост ренты, шанс попадания соперников следующим броском и остаток денег после постройки."
    result = []
    for name, description in descriptions.items():
        fields = _parameters(s, name, options)
        params = dict(type="object", required=[key for key in fields if key not in ("player", "next_lot", "next_price")],
                      additionalProperties=False, properties=fields)
        result.append(dict(type="function", function=dict(name=name, description=description,
                                                          parameters=params)))
    return result


def _group(lot):
    if lot in STATIONS:
        return STATIONS
    if lot in UTILITIES:
        return UTILITIES
    return GROUPS[BOARD[lot].group]


def _completes(s, player, lot):
    return all(s["owners"][j] == player for j in _group(lot) if j != lot)


def evaluate_purchase(s, options, price):
    me = s["me"]
    if s["phase"] == "auction":
        resolve(dict(action="limit", amount=price), options)
        lot = s["auction"]["lot"]
    else:
        lot = s["players"][me]["pos"]
        if price != BOARD[lot].price:
            raise ValueError("При покупке действует номинал.")
    cash = s["players"][me]["cash"] - price
    blocked = [p["id"] for p in s["players"] if not p["out"] and p["id"] != me
               and _completes(s, p["id"], lot)]
    result = dict(lot=lot, nominal=BOARD[lot].price, price=price, cash_after=cash,
                  completes_set=_completes(s, me, lot), blocks_players=blocked,
                  next_roll_without_cards=_risk(s, cash))
    if result["completes_set"] and BOARD[lot].kind == "lot":
        result["cash_after_first_house"] = s["players"][me]["cash"] - first_house_budget(s, lot, price)
    if s["phase"] == "auction":
        # Одна проверка даёт ориентиры и для более дешёвой ставки. Торги не запускаем.
        minimum = options["limit"]["amount"][0]
        balance = s["players"][me]["cash"]
        dropped = s["auction"]["dropped"]
        result["risk_before_bid"] = _risk(s, balance)["insufficient_out_of_36"]
        result["minimum_bid"] = dict(
            price=minimum,
            cash_after=balance - minimum,
            capital_gain=BOARD[lot].price - minimum,
            insufficient_out_of_36=_risk(s, balance - minimum)["insufficient_out_of_36"],
            can_be_outbid=any(
                p["id"] != me and not p["out"] and not dropped[p["id"]] and p["cash"] > minimum
                for p in s["players"]
            ),
        )
    return result


def _chain(s, options, lot, price, next_lot, next_price):
    """Оценка двух согласий и альтернативы, где второй продавец отказывает."""
    pair = next((p for p in two_lot_options(s, options) if lot in p["lots"]), None)
    if not pair:
        if next_lot is not None or next_price is not None:
            raise ValueError("Для покупки двух участков выбери пару из offer.pairs.")
        return None
    other = next(i for i in pair["lots"] if i != lot)
    if next_lot is not None and next_lot != other:
        raise ValueError(f"Второй участок этой улицы — {other}.")
    low, high = options["offer"]["price_by_lot"][other]
    if next_price is None:
        next_price = max(low, BOARD[other].price)
    elif not low <= next_price <= high:
        raise ValueError(f"Цена второго предложения должна быть от {low} до {high}.")

    me = s["me"]
    cash = s["players"][me]["cash"]
    capital = [p["capital"] for p in s["players"]]
    for i, cost in [(lot, price), (other, next_price)]:
        premium = cost - BOARD[i].price
        capital[me] -= premium
        capital[s["owners"][i]] += premium
    rival = max(capital[p["id"]] for p in s["players"] if p["id"] != me and not p["out"])
    after = cash - price - next_price - BOARD[lot].build
    return dict(next_lot=other, next_seller=s["owners"][other], assumed_price=next_price,
                cash_if_refused=cash-price, cash_with_house=after,
                enough_cash=after >= 0, capital_delta=capital[me]-s["players"][me]["capital"],
                lead_after=capital[me]-rival)


def evaluate_trade(s, options, history, price, lot=None, player=None, next_lot=None, next_price=None):
    """Различаем чью-то оферту, собственную продажу и ответ покупателя."""
    me = s["me"]
    if s["phase"] == "reply":
        trade = s["trade"]
        buyer, seller, lot = trade["from"], trade["to"], trade["lot"]
        if price != trade["price"]:
            resolve(dict(action="counter", price=price), options)
    elif lot in options.get("offer", {}).get("price_by_lot", {}):
        resolve(dict(action="offer", lot=lot, price=price), options)
        buyer, seller = me, s["owners"][lot]
        if player is not None and seller != player:
            raise ValueError("Продавец не владеет участком.")
    else:
        buyers = options.get("sell", {}).get("max_price_by_lot_then_buyer", {}).get(lot, {})
        if not buyers:
            raise ValueError("Участок недоступен для сделки. Выбери участок из списка или roll.")
        if player is None:
            if len(buyers) != 1:
                raise ValueError("При продаже укажи, кто из возможных покупателей получит участок.")
            player = next(iter(buyers))
        resolve(dict(action="sell", lot=lot, price=price, buyer=player), options)
        buyer, seller = player, me

    t = BOARD[lot]
    interest = t.interest if s["mortgaged"][lot] else 0
    book = t.price - (t.mortgage + interest if s["mortgaged"][lot] else 0)
    # Основной сценарий для заложенного участка — оставить залог и уплатить проценты.
    buyer_cash = s["players"][buyer]["cash"] - price - interest
    seller_cash = s["players"][seller]["cash"] + price
    complete = _completes(s, buyer, lot)
    can_build = (complete and t.kind == "lot" and buyer_cash >= t.build
                 and s["stock"]["houses"] > 0 and not any(s["mortgaged"][j] for j in _group(lot)))
    # Для оценки ренты после продажи меняется только копия массива владельцев.
    after = dict(s, owners=s["owners"].copy())
    after["owners"][lot] = buyer
    offers = [h["price"] for h in history if h["lot"] == lot and h["buyer"] == buyer
              and h["seller"] == seller and h["type"] in ("offer", "sell", "counter")]
    result = dict(
        lot=lot, nominal=t.price, price=price, buyer=buyer, seller=seller,
        my_role="buyer" if me == buyer else "seller",
        buyer_cash=buyer_cash, seller_cash=seller_cash, mortgage_interest=interest,
        buyer_capital_delta=book - price - interest, seller_capital_delta=price - book,
        buyer_completes_set=complete, seller_loses_set=_completes(s, seller, lot),
        buyer_can_build_in_group=can_build, recent_prices=offers[-2:],
        next_roll_without_cards=_risk(after, buyer_cash if buyer == me else seller_cash),
    )
    if me == buyer and s["phase"] == "roll":
        chain = _chain(s, options, lot, price, next_lot, next_price)
        if chain:
            result["if_both_accept"] = chain
    elif next_lot is not None or next_price is not None:
        raise ValueError("Второй участок возможен только при покупке пары до броска.")
    if me == seller:
        result["min_sale_price"] = sale_minimum(s, buyer, lot)
    if complete and t.kind == "lot":
        result["buyer_cash_after_first_house"] = s["players"][buyer]["cash"] - first_house_budget(s, lot, price)
    return result


def _building_costs(s, options):
    result = []
    for lot in options["build"]["lots"]:
        t = BOARD[lot]
        gain = t.rents[s["levels"][lot] + 1] - s["rent"][lot]
        result.append(dict(lot=lot, cost=t.build, rent_gain=gain,
                           visits_to_pay_back=(t.build + gain - 1) // gain if gain > 0 else None,
                           cash_after=s["players"][s["me"]]["cash"] - t.build))
    return result


def compare_buildings(s, options):
    """Прямые попадания одним броском. В тюрьме предполагаем попытку выйти по дублю."""
    choices = _building_costs(s, options)
    for choice in choices:
        choice["rent_after"] = s["rent"][choice["lot"]] + choice["rent_gain"]
        hits = {}
        for p in s["players"]:
            if p["out"] or p["id"] == s["me"]:
                continue
            if s["round"] == s["limit"] and p["id"] < s["active"]:
                continue  # В последнем раунде этот игрок уже сходил.
            distance = (choice["lot"] - p["pos"]) % len(BOARD)
            hits[p["id"]] = sum(
                a + b == distance and (p["jail"] <= 1 or a == b)
                for a in range(1, 7) for b in range(1, 7)
            )
        choice["hits_out_of_36"] = hits
    return choices


def building_hint(s, options):
    """Один вариант для первого запроса. Решение остаётся за моделью."""
    reserve = cash_reserve(s)
    if s["round"] == s["limit"]:
        # Окупаемость за много ходов больше не показатель. Важны ближайшие броски.
        return {"reserve": reserve}
    choices = [c for c in _building_costs(s, options)
               if c["cash_after"] >= reserve and c["rent_gain"] > 0]
    if not choices:
        return {"reserve": reserve}
    best = max(choices, key=lambda c: c["rent_gain"] / c["cost"])
    return {"reserve": reserve, **best}


def run(name, args, s, options, history):
    available = {t["function"]["name"]: t["function"]["parameters"] for t in schemas(s, options)}
    if name not in available:
        raise ValueError("Инструмент недоступен.")
    required = set(available[name]["required"])
    allowed = set(available[name]["properties"])
    if name == "evaluate_trade" and s["phase"] == "roll":
        # Старые клиенты могут явно передать владельца. Проверим, что он верный.
        allowed.add("player")
    if not isinstance(args, dict) or not required <= set(args) <= allowed:
        raise ValueError("Проверь поля инструмента. Обязательные поля: " + ", ".join(sorted(required)))
    if any(type(v) is not int or v < 0 for v in args.values()):
        raise ValueError("Аргументы инструмента должны быть неотрицательными целыми числами.")
    if name == "evaluate_purchase":
        return evaluate_purchase(s, options, **args)
    if name == "evaluate_trade":
        return evaluate_trade(s, options, history, **args)
    return compare_buildings(s, options)


def execute(call, allowed, s, options, history, attempt=None):
    if attempt is None:
        attempt = {}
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
    attempt["name"] = f["name"]
    attempt["reason"] = "Неверный формат аргументов."
    args = json.loads(f["arguments"])
    if not isinstance(args, dict):
        raise ValueError("Параметры должны быть объектом.")
    # При ошибке сохраняем лишь известные числовые поля, без исходного ответа модели.
    attempt["arguments"] = {k: args[k] for k in ("lot", "player", "price", "next_lot", "next_price") if type(args.get(k)) is int}
    try:
        result = run(f["name"], args, s, options, history)
    except ValueError as err:
        attempt["reason"] = str(err)  # Сообщения проверок в run и resolve написаны нами.
        raise
    return dict(
        role="tool",
        tool_call_id=call["id"],
        content=json.dumps(result, ensure_ascii=False, separators=(",", ":")),
    )
