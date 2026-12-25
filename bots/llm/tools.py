"""Ситуационные инструменты. Получают снимок, а не изменяемый объект Game."""

from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm.economy import can_resell, network_change, network_income, offer_scenarios, street_growth
from bots.llm.market import analyze_market, get_opponent_profile, past_interest
from bots.llm.state import first_house_budget, resolve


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


def available(s, options):
    """Имена и аргументы расчётов, которые можно запросить в текущей позиции."""
    queries = {}
    if "buy" in options or "limit" in options:
        queries["evaluate_purchase"] = ["price"]
    if {"offer", "sell", "accept", "counter"} & options.keys():
        queries["evaluate_trade"] = ["price"] if s["phase"] == "reply" else ["lot", "price"]
    if "build" in options:
        queries["compare_buildings"] = []
    if "evaluate_trade" in queries:
        if len(s["players"]) > 2 or s.get("memory"):
            queries["analyze_market"] = ["lot"]
        if s.get("_samples"):
            queries["get_opponent_profile"] = ["player_id"]
    return queries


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


def _chain(s, options, lot, price):
    """Оценка двух согласий и альтернативы, где второй продавец отказывает."""
    group = GROUPS.get(BOARD[lot].group, ())
    if len(group) != 3 or s["trades_left"] < 2 or not s["stock"]["houses"]:
        return None
    if any(s["mortgaged"][i] for i in group):
        return None
    missing = [i for i in group if i != lot and s["owners"][i] != s["me"]]
    prices = options["offer"]["price_by_lot"]
    if len(missing) != 1 or missing[0] not in prices:
        return None
    other = missing[0]
    low = prices[other][0]
    next_price = max(low, BOARD[other].price)
    cash = s["players"][s["me"]]["cash"]
    delta, lead = purchase_margin(s, [(lot, price), (other, next_price)])
    after = cash - price - next_price - BOARD[lot].build
    return dict(next_lot=other, next_seller=s["owners"][other], assumed_price=next_price,
                cash_if_refused=cash - price, cash_with_house=after,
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


def evaluate_trade(s, options, history, price, lot=None):
    """При ответе участок уже известен. При продаже сравниваем всех покупателей."""
    me = s["me"]
    if s["phase"] == "reply":
        trade = s["trade"]
        buyer, seller, lot = trade["from"], trade["to"], trade["lot"]
        if price != trade["price"]:
            resolve(dict(action="counter", price=price), options)
    elif lot in options.get("offer", {}).get("price_by_lot", {}):
        resolve(dict(action="offer", lot=lot, price=price), options)
        buyer, seller = me, s["owners"][lot]
    else:
        buyers = options.get("sell", {}).get("max_price_by_lot_then_buyer", {}).get(lot, {})
        if not buyers:
            raise ValueError("Участок недоступен для сделки. Выбери участок из списка или roll.")
        if len(buyers) > 1:
            if not 1 <= price <= max(buyers.values()):
                raise ValueError(f"Допустимая цена продажи от 1 до {max(buyers.values())} включительно.")
            return _compare_buyers(s, options, history, lot, price, buyers)
        buyer, seller = next(iter(buyers)), me
        resolve(dict(action="sell", lot=lot, price=price, buyer=buyer), options)

    trade = _trade_effects(s, options, history, lot, price, buyer, seller)
    if s["phase"] == "reply":
        trade["priced_action"] = "accept" if price == s["trade"]["price"] else "counter"
        trade["current_offer"] = s["trade"]["price"]
    if can_resell(s) and me == buyer and not s["mortgaged"][lot]:
        # Подсветим историю именно проверяемого участка. Заявки уже закрыты.
        demand = [dict(bid, profit_at_past_bid=bid["bid"] - price,
                       cash_now=s["players"][bid["buyer"]]["cash"])
                  for bid in past_interest(s, lot)]
        if demand:
            trade["past_demand"] = demand
    return trade


def _trade_effects(s, options, history, lot, price, buyer, seller):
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
        chain = _chain(s, options, lot, price)
        if chain:
            result["if_both_accept"] = chain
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
    fields = available(s, options).get(name)
    if fields is None or set(args) != set(fields):
        raise ValueError("Инструмент или его параметры недоступны.")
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
