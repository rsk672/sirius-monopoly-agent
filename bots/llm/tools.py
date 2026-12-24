"""Ситуационные инструменты. Получают снимок, а не изменяемый объект Game."""

import json
from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm.state import completes_street, first_house_budget, resolve, sale_minimum, two_lot_options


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


def _payments(s):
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
    return needs


def _risk(s, cash):
    needs = _payments(s)
    return {"insufficient_out_of_36": sum(x > cash for x in needs), "max_needed": max(needs)}


MIN_CASH_RESERVE = 150
OPENING_PERCENT = 50


def _future_rent_buffer(s):
    """Средняя часть крупной ренты сверх подушки на втором броске, без карт и сделок."""
    p = s["players"][s["me"]]
    if s["round"] == s["limit"] or p["jail"]:
        return 0
    # Число способов набрать 2..12. Пропускаем траектории с отправкой в тюрьму.
    weights = (1, 2, 3, 4, 5, 6, 5, 4, 3, 2, 1)
    doubles = s["doubles"] if p["id"] == s["active"] else 0
    total = 0
    for distance in range(4, 25):
        pos = p["pos"] + distance
        lot = pos % len(BOARD)
        if BOARD[lot].kind != "lot" or s["owners"][lot] == p["id"]:
            continue
        excess = _rent(s, lot, 0) - MIN_CASH_RESERVE - (200 if pos >= len(BOARD) else 0)
        if excess <= 0:
            continue
        for first in range(max(2, distance - 12), min(12, distance - 2) + 1):
            if BOARD[(p["pos"] + first) % len(BOARD)].kind == "go_to_jail":
                continue
            second = distance - first
            ways = weights[first - 2] * weights[second - 2]
            if doubles == 2 and first % 2 == 0:
                ways -= weights[second - 2]
            elif doubles == 1 and first % 2 == second % 2 == 0:
                ways -= 1
            total += ways * excess
    return (total + 1295) // 1296


def cash_reserve(s):
    """Покрываем 35 исходов из 36. Для редкого пика учитываем залог вне полных групп."""
    needs = sorted(_payments(s))
    me = s["me"]
    collateral = sum(
        BOARD[i].mortgage for i, owner in enumerate(s["owners"])
        if owner == me and not s["mortgaged"][i] and BOARD[i].mortgage
        and not _completes(s, me, i)
    )
    # Сохраняем базовую подушку плюс средний платёж. Не тратим весь залог на один риск.
    buffer = MIN_CASH_RESERVE + (sum(needs) + 35) // 36 + _future_rent_buffer(s)
    return max(buffer, needs[-2], needs[-1] - collateral // 2)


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


def purchase_view(s):
    """Фиксированная цена. Для сравнения с торгами нужны группа и бюджеты участников."""
    me = s["me"]
    player = s["players"][me]
    lot = player["pos"]
    tile = BOARD[lot]
    view = dict(phase="buy", me=me, round=s["round"], limit=s["limit"],
                lot=lot, kind=tile.kind, nominal=tile.price, cash=player["cash"],
                cash_after=player["cash"] - tile.price,
                group_owners={i: s["owners"][i] for i in _group(lot) if i != lot},
                rivals_cash={p["id"]: p["cash"] for p in s["players"] if p["id"] != me and not p["out"]})
    if tile.kind == "lot":
        view.update(house_cost=tile.build, houses=s["stock"]["houses"],
                    mortgaged=[i for i in _group(lot) if s["mortgaged"][i]])
    if s.get("memory", {}).get("plan"):
        view["plan"] = s["memory"]["plan"]
    return view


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


def street_targets(s, options):
    """Бюджет на последнюю покупку. Согласие продавца не предполагается."""
    me = s["me"]
    cash = s["players"][me]["cash"]
    targets = []
    if not s["stock"]["houses"]:
        return targets
    for lot, (low, high) in options.get("offer", {}).get("price_by_lot", {}).items():
        if not completes_street(s, me, lot):
            continue
        after = dict(s, owners=s["owners"].copy())
        after["owners"][lot] = me
        budget = cash - cash_reserve(after) - first_house_budget(s, lot, 0)
        nominal = BOARD[lot].price
        # После отказа не повторяем торг с шагом в один доллар.
        bid = max(nominal, low - 1 + max(1, nominal // 10))
        cap = max(0, min(high, budget))
        target = dict(lot=lot, max_with_house=cap)
        if bid <= cap:
            target["suggested_bid"] = bid
        else:
            target["shortfall"] = bid - budget
        targets.append(target)
    return sorted(targets, key=lambda x: x.get("shortfall", 0))


def funding_sale(s, options, target):
    """Один одиночный участок, продажа которого покрывает нехватку без новой монополии."""
    if s["trades_left"] < 2:
        return None
    me = s["me"]
    closing = target["lot"]
    candidates = []
    for lot, limits in options.get("sell", {}).get("max_price_by_lot_then_buyer", {}).items():
        group = _group(lot)
        if closing in group or any(s["owners"][i] == me for i in group if i != lot):
            continue
        for buyer, high in limits.items():
            price = sale_minimum(s, buyer, lot)
            if not target["shortfall"] <= price <= high or _completes(s, buyer, lot):
                continue
            # Проданный участок может стать источником новой ренты и перестаёт быть залогом.
            after = dict(s, owners=s["owners"].copy())
            after["owners"][closing] = me
            before = cash_reserve(after)
            after["owners"][lot] = buyer
            if price - target["shortfall"] < cash_reserve(after) - before:
                continue
            candidates.append((price, s["players"][buyer]["capital"], lot, buyer))
    if candidates:
        price, _, lot, buyer = min(candidates)
        return dict(lot=lot, buyer=buyer, price=price)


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
        left = s["players"][buyer]["cash"] - first_house_budget(s, lot, price)
        result["buyer_cash_after_first_house"] = left
        result["buyer_free_after_house"] = left - cash_reserve(dict(after, me=buyer))
    return result


def trade_brief(facts, compact=False):
    """Компактная оценка сделки для первого запроса без инструментов."""
    keys = (
        "lot", "nominal", "price", "buyer", "seller", "my_role",
        "buyer_cash", "seller_cash", "mortgage_interest",
        "buyer_capital_delta", "seller_capital_delta",
        "buyer_completes_set", "seller_loses_set", "buyer_can_build_in_group",
        "recent_prices", "next_roll_without_cards", "min_sale_price",
        "buyer_cash_after_first_house", "buyer_free_after_house", "if_both_accept",
    )
    if compact:
        keys = (
            "lot", "nominal", "price", "buyer", "seller", "my_role",
            "buyer_cash", "seller_cash", "buyer_capital_delta", "seller_capital_delta",
            "buyer_completes_set", "seller_loses_set", "buyer_can_build_in_group",
        )
    return {key: facts[key] for key in keys if key in facts}


def roll_needs_model(s, options, reserve=None):
    """Достаточно ли значимых вариантов до броска, чтобы спрашивать модель."""
    me = s["me"]
    player = s["players"][me]
    if player["jail"] or "redeem" in options:
        return True
    if "build" in options:
        # В последнем раунде окупаемость другая, а hint намеренно без lot.
        if s["round"] == s["limit"] or building_hint(s, options).get("lot") is not None:
            return True
    offers = options.get("offer", {}).get("price_by_lot", {})
    if offers:
        if two_lot_options(s, options):
            return True
        rivals_need = set()
        for other in s["players"]:
            if other["out"] or other["id"] == me:
                continue
            for lots in (*GROUPS.values(), STATIONS, UTILITIES):
                missing = [i for i in lots if s["owners"][i] != other["id"]]
                if len(missing) == 1:
                    rivals_need.add(missing[0])
        for lot in offers:
            if completes_street(s, me, lot) or lot in rivals_need:
                return True
            # Начало или продолжение своей улицы: одиночный лот может быть полезен.
            if any(s["owners"][j] == me for j in _group(lot) if j != lot):
                return True
    sells = options.get("sell", {}).get("max_price_by_lot_then_buyer", {})
    if sells:
        # Не отдаём сопернику последний участок его улицы без решения модели.
        for lot, buyers in sells.items():
            if any(buyer != me and _completes(s, buyer, lot) for buyer in buyers):
                return True
        if reserve is not None and player["cash"] < reserve:
            return True
    return False


def _building_costs(s, options):
    result = []
    for lot in options["build"]["lots"]:
        t = BOARD[lot]
        gain = t.rents[s["levels"][lot] + 1] - s["rent"][lot]
        result.append(dict(lot=lot, level_after=s["levels"][lot] + 1, cost=t.build, rent_gain=gain,
                           resale_loss=t.build - t.build // 2,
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
        choice["expected_gain"] = round(choice["rent_gain"] * sum(hits.values()) / 36, 2)
    return choices


def building_hint(s, options, comparison=None):
    """Один вариант для первого запроса. Решение остаётся за моделью."""
    reserve = cash_reserve(s)
    if s["round"] == s["limit"]:
        # Окупаемость за много ходов больше не показатель. Важны ближайшие броски.
        return {"reserve": reserve}
    if comparison is None:
        comparison = compare_buildings(s, options)
    choices = [c for c in comparison
               if c["cash_after"] >= reserve and c["rent_gain"] > 0]
    if not choices:
        return {"reserve": reserve}
    # При равной ближайшей выгоде предпочитаем больший прирост ренты за единицу цены.
    best = max(choices, key=lambda c: (c["expected_gain"] / c["cost"], c["rent_gain"] / c["cost"]))
    return dict(reserve=reserve, **{k: v for k, v in best.items() if k != "hits_out_of_36"})


def previous_offer(s, history):
    """Предыдущее предложение того же покупателя по тому же участку в этом раунде."""
    trade = s["trade"]
    if s.get("memory", {}).get("mode", "off") == "off" or trade["to"] != s["me"]:
        return None
    # Последнее событие в истории движка — текущая оферта.
    counter = None
    for event in reversed(history[:-1]):
        if event["round"] != s["round"]:
            break
        if event["lot"] != trade["lot"]:
            continue
        if event["type"] == "accept":
            break
        if (event["buyer"], event["seller"]) != (trade["from"], trade["to"]):
            continue
        if event["type"] == "counter":
            counter = event["price"]
        elif event["type"] == "offer":
            return dict(previous_offer=event["price"], rejected_counter=counter,
                        difference=trade["price"] - event["price"])
    return None


def _counter_prices(facts, bounds, previous):
    """Примеры в допустимом диапазоне. Модель может назвать свою цену."""
    low, high = bounds
    low = max(low, facts["min_sale_price"])
    rejected = previous and previous["rejected_counter"]
    if rejected:
        high = min(high, rejected - 1)
    if low > high:
        return []
    nominal = facts["nominal"]
    prices = {min(high, target) for target in (nominal, nominal * 3 // 2, nominal * 2)
              if target >= low}
    if facts["min_sale_price"] == low:
        prices.add(low)
    if rejected or not prices:
        prices.add((low + high) // 2)
    return sorted(prices)


def preview(s, options, history, reserve, previous=None):
    """Автоматические проверки известных вариантов. Альтернативные цены выбирает модель."""
    if "build" in options:
        return "compare_buildings", compare_buildings(s, options)
    if "buy" in options or "limit" in options:
        player = s["players"][s["me"]]
        if "limit" in options:
            low, high = options["limit"]["amount"]
            price = max(low, min(high, player["cash"] - reserve, BOARD[s["auction"]["lot"]].price))
        else:
            price = BOARD[player["pos"]].price
        facts = evaluate_purchase(s, options, price)
        keys = ("price", "cash_after", "completes_set", "blocks_players", "cash_after_first_house")
        brief = {k: facts[k] for k in keys if k in facts}
        if "minimum_bid" in facts:
            brief["minimum_bid"] = facts["minimum_bid"]
        name = "evaluate_purchase"
    elif "accept" in options:
        facts = evaluate_trade(s, options, history, s["trade"]["price"])
        role = facts["my_role"]
        brief = dict(price=facts["price"], cash_after=facts[role + "_cash"],
                     capital_delta=facts[role + "_capital_delta"],
                     buyer_can_build=facts["buyer_can_build_in_group"])
        if "buyer_cash_after_first_house" in facts:
            brief["buyer_cash_after_first_house"] = facts["buyer_cash_after_first_house"]
            brief["buyer_free_after_house"] = facts["buyer_free_after_house"]
        if "counter" in options:
            alternatives = []
            for price in _counter_prices(facts, options["counter"]["price"], previous):
                alt = evaluate_trade(s, options, history, price)
                alternatives.append(dict(price=price, capital_delta=alt["seller_capital_delta"],
                                         buyer_can_build=alt["buyer_can_build_in_group"]))
            brief["counters"] = alternatives
        name = "evaluate_trade"
    else:
        return None, None
    brief.update(facts["next_roll_without_cards"])
    return name, brief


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
