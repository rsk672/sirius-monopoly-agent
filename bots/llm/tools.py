"""Ситуационные инструменты. Получают снимок, а не изменяемый объект Game."""

import json
from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm.economy import can_resell, network_change, network_income, offer_scenarios, resale, street_growth
from bots.llm.market import analyze_market, get_opponent_profile, past_interest
from bots.llm.state import first_house_budget, resolve, two_lot_options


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


def _parameters(s, name, options):
    """Формируем схему на этом ходу. Не просим модель угадывать владельца участка."""
    if name in ("analyze_market", "get_opponent_profile"):
        fields = {"lot": dict(type="integer", description="Номер участка на поле.")}
        if name == "get_opponent_profile":
            fields["player_id"] = dict(type="integer", enum=[
                p["id"] for p in s["players"] if p["id"] != s["me"] and not p["out"]
            ])
        return fields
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
        fields = {"price": dict(type="integer", enum=[price], description="Цена из предложения.")}
        if can_resell(s) and not s["mortgaged"][s["trade"]["lot"]]:
            _resale_fields(s, fields, exclude=s["trade"]["to"])
        return fields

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
            "Для каждого из них проверяй только более высокую цену. "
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
                                description="При продаже укажи покупателя для подробного расчёта или пропусти для сравнения всех по этой цене.")
    if can_resell(s) and any(not s["mortgaged"][lot] for lot in bids):
        _resale_fields(s, fields)
    return fields


def _resale_fields(s, fields, exclude=None):
    buyers = [p["id"] for p in s["players"] if p["id"] not in (s["me"], exclude) and not p["out"]]
    if len(buyers) >= (2 if exclude is None else 1):
        fields["resell_to"] = dict(type="integer", enum=buyers,
                                  description="Третий игрок для расчёта перепродажи вместе с resell_price.")
        fields["resell_price"] = dict(type="integer", minimum=1, description="Предполагаемая цена перепродажи.")


def schemas(s, options):
    """Модель видит только инструменты для текущей фазы."""
    descriptions = {}
    if "buy" in options or "limit" in options:
        descriptions["evaluate_purchase"] = "Проверь цену покупки или потолок ставки до решения. Покажет остаток денег, риск платежей, сбор группы и блокировку соперника."
    if "offer" in options or "sell" in options or "accept" in options or "counter" in options:
        descriptions["evaluate_trade"] = "Проверь конкретную сделку до предложения или согласия. Покажет твою роль, изменение капитала сторон, возможность строить и риск нехватки денег."
    if "build" in options:
        descriptions["compare_buildings"] = "Сравни прирост ренты, шанс попадания соперников следующим броском и остаток денег после постройки."
    if "evaluate_trade" in descriptions:
        if len(s["players"]) > 2 or s.get("memory"):
            descriptions["analyze_market"] = "Для кого ценен участок? Сравни бюджеты, стройку, сеть и прошлый спрос."
        if s.get("_samples"):
            descriptions["get_opponent_profile"] = "Ответы соперника в роли продавца и покупателя. lot уточняет последние сделки."
    result = []
    for name, description in descriptions.items():
        fields = _parameters(s, name, options)
        required = ["player_id"] if name == "get_opponent_profile" else [k for k in fields if k in ("lot", "price")]
        params = dict(type="object", required=required,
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
    result["capital_if_won"] = s["players"][me]["capital"] + BOARD[lot].price - price
    if lot in STATIONS or lot in UTILITIES:
        result["network"] = network_change(s, lot, me)
    result["rent_if_won"] = _rent(dict(s, owners=[me if i == lot else owner
                                                 for i, owner in enumerate(s["owners"])]), lot, 7)
    if s["phase"] == "auction":
        # Одна проверка даёт ориентиры и для более дешёвой ставки. Торги не запускаем.
        minimum = options["limit"]["amount"][0]
        balance = s["players"][me]["cash"]
        dropped = s["auction"]["dropped"]
        result["other_bidders"] = [
            dict(player=p["id"], cash=p["cash"], owns_in_group=sum(
                s["owners"][j] == p["id"] for j in _group(lot)))
            for p in s["players"] if p["id"] != me and not p["out"] and not dropped[p["id"]]
        ]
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


def purchase_margin(s, purchases):
    """Изменение капитала и отрыв после покупок незаложенных участков."""
    me = s["me"]
    capital = [p["capital"] for p in s["players"]]
    for lot, price in purchases:
        premium = price - BOARD[lot].price
        capital[me] -= premium
        capital[s["owners"][lot]] += premium
    rival = max(capital[p["id"]] for p in s["players"] if p["id"] != me and not p["out"])
    return capital[me] - s["players"][me]["capital"], capital[me] - rival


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

    cash = s["players"][s["me"]]["cash"]
    delta, lead = purchase_margin(s, [(lot, price), (other, next_price)])
    after = cash - price - next_price - BOARD[lot].build
    return dict(next_lot=other, next_seller=s["owners"][other], assumed_price=next_price,
                cash_if_refused=cash-price, cash_with_house=after,
                enough_cash=after >= 0, capital_delta=delta, lead_after=lead)


def _construction_scenario(s, trade):
    """Проверяемая возможность после передачи улицы. Не ждём, что покупатель точно так поступит."""
    if not trade["buyer_can_build_in_group"]:
        return
    lot = trade["lot"]
    group = GROUPS[BOARD[lot].group]
    houses = min(len(group) * 4, s["stock"]["houses"], trade["buyer_cash"] // BOARD[lot].build)
    levels = min(4, (houses + len(group) - 1) // len(group))
    trade["possible_build"] = dict(
        houses_on_street=houses, max_houses_on_this_lot=levels,
        cost=houses * BOARD[lot].build, possible_rent_here=BOARD[lot].rents[levels],
    )


def evaluate_trade(s, options, history, price, lot=None, player=None, next_lot=None, next_price=None,
                   resell_to=None, resell_price=None):
    """Различаем чью-то оферту, собственную продажу и ответ покупателя."""
    me = s["me"]
    broker = resell_to is not None or resell_price is not None
    if broker and ((s["phase"] != "reply" and lot not in options.get("offer", {}).get("price_by_lot", {}))
                   or next_lot is not None or next_price is not None):
        raise ValueError("Для перепродажи оцени одну покупку у другого владельца.")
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
        if player is None and len(buyers) > 1:
            if next_lot is not None or next_price is not None:
                raise ValueError("Второй участок возможен только при покупке пары до броска.")
            if not 1 <= price <= max(buyers.values()):
                raise ValueError(f"Допустимая цена продажи от 1 до {max(buyers.values())} включительно.")
            return _compare_buyers(s, options, history, lot, price, buyers)
        if player is None:
            player = next(iter(buyers))
        resolve(dict(action="sell", lot=lot, price=price, buyer=player), options)
        buyer, seller = player, me

    trade = _trade_effects(s, options, history, lot, price, buyer, seller, next_lot, next_price)
    if s["phase"] == "reply":
        trade["priced_action"] = "accept" if price == s["trade"]["price"] else "counter"
        trade["current_offer"] = s["trade"]["price"]
    if broker:
        # Цепочка перепродажи и покупка пары — разные сценарии.
        trade.pop("if_both_accept", None)
        scenario = resale(s, trade, resell_to, resell_price)
        # После двух согласий лот оказывается у третьего игрока. Его набор и деньги
        # такие же, как при прямой покупке у исходного владельца по второй цене.
        final = _trade_effects(s, options, history, lot, resell_price, resell_to, seller)
        for field in ("buyer_cash", "buyer_completes_set", "buyer_can_build_in_group", "possible_build", "street_growth"):
            if field in final:
                scenario["if_accepted"][field] = final[field]
        if "network" in final:
            scenario["if_accepted"]["buyer_network"] = final["network"]["buyer"]
        trade["resale"] = scenario
    elif can_resell(s) and me == buyer and not s["mortgaged"][lot]:
        # Подсветим историю именно проверяемого участка. Заявки уже закрыты.
        demand = [dict(bid, profit_at_past_bid=bid["bid"] - price,
                       cash_now=s["players"][bid["buyer"]]["cash"])
                  for bid in (past_interest(s, lot) or s.get("memory", {}).get("past_bids", []))
                  if bid["lot"] == lot and bid["buyer"] not in (buyer, seller)]
        if demand:
            trade["past_demand"] = demand
    return trade


def _trade_effects(s, options, history, lot, price, buyer, seller, next_lot=None, next_price=None):
    me = s["me"]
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
    result["buyer_gap_vs_reject"] = offer_scenarios(
        s, lot, buyer, result["buyer_capital_delta"], result["seller_capital_delta"])
    if lot in STATIONS or lot in UTILITIES:
        result["network"] = network_change(s, lot, buyer)
        income = network_income(s, result["network"])
        result["net_one_visit_each"] = income
        result["capital_delta_with_these_visits"] = {
            who: income[who] + result[who + "_capital_delta"] for who in ("buyer", "seller")
        }
    if me == buyer and s["phase"] == "roll":
        chain = _chain(s, options, lot, price, next_lot, next_price)
        if chain:
            result["if_both_accept"] = chain
    elif next_lot is not None or next_price is not None:
        raise ValueError("Второй участок возможен только при покупке пары до броска.")
    group = _group(lot)
    result["rent_change"] = [
        dict(lot=i, before=_rent(s, i, 7), after=_rent(after, i, 7))
        for i in group if _rent(s, i, 7) != _rent(after, i, 7) or i == lot
    ]
    result["seller_other_in_group"] = sum(s["owners"][i] == seller for i in group if i != lot)
    result["buyer_other_in_group"] = sum(s["owners"][i] == buyer for i in group if i != lot)
    result["rent_if_three_houses_each"] = (
        dict(cost=sum(3 * BOARD[i].build for i in group), rent_at_lot=t.rents[3])
        if complete and t.kind == "lot" else None
    )
    if complete and t.kind == "lot":
        result["buyer_cash_after_first_house"] = s["players"][buyer]["cash"] - first_house_budget(s, lot, price)
        result["street_growth"] = street_growth(s, buyer, lot, price)
    _construction_scenario(s, result)
    return result


def _compare_buyers(s, options, history, lot, price, buyers):
    """Каждый вариант — отдельная продажа на том же поле. Покупателя выбирает модель."""
    summary = dict(lot=lot, price=price, my_role="seller", nominal=BOARD[lot].price, by_buyer={})
    fields = ("buyer_cash", "buyer_completes_set", "buyer_can_build_in_group", "possible_build", "network", "street_growth")
    for buyer, maximum in buyers.items():
        if price <= maximum:
            trade = _trade_effects(s, options, history, lot, price, buyer, s["me"])
            if not summary["by_buyer"]:
                for key in ("seller_cash", "seller_capital_delta", "seller_loses_set"):
                    summary[key] = trade[key]
            summary["by_buyer"][buyer] = {key: trade[key] for key in fields if key in trade}
    return summary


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
    if name == "get_opponent_profile":
        return get_opponent_profile(s, **args)
    if name == "analyze_market":
        return analyze_market(s, **args)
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
    attempt["arguments"] = {k: args[k] for k in ("lot", "player", "player_id", "price", "next_lot", "next_price",
                                               "resell_to", "resell_price") if type(args.get(k)) is int}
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
