"""Экономика поля. Только открытые данные и сценарии по запросу игрока."""

from engine import BOARD, GROUPS, STATIONS, UTILITIES


def network(s, owner, lots=STATIONS):
    """Сколько заплатят за одно попадание на каждую клетку этой сети."""
    owned = [j for j in lots if s["owners"][j] == owner]
    if not owned:
        return dict(count=0, active=0, per_hit=0, one_each=0)
    active = sum(not s["mortgaged"][j] for j in owned)
    # Как в Game.rent, станции под залогом входят в размер сети.
    if lots == STATIONS:
        rate = (25, 50, 100, 200)[len(owned) - 1]
    else:
        rate = 7 * (10 if len(owned) == 2 else 4)
    return dict(count=len(owned), active=active, per_hit=rate, one_each=rate * active)


def network_change(s, lot, buyer):
    """Тарифы до и после передачи без будущей стройки или снятия залога."""
    lots = STATIONS if lot in STATIONS else UTILITIES
    after = dict(s, owners=s["owners"].copy())
    after["owners"][lot] = buyer
    result = {}
    for role, pid in (("buyer", buyer), ("seller", s["owners"][lot])):
        if pid < 0:
            continue
        old, new = network(s, pid, lots), network(after, pid, lots)
        result[role] = dict(player=pid, before=old, after=new, delta_one_each=new["one_each"] - old["one_each"])
    return result


def network_income(s, change):
    """Каждый игрок один раз попал на каждую клетку сети. Свои клетки бесплатны."""
    players = sum(not p["out"] for p in s["players"])
    buyer_gain = change["buyer"]["delta_one_each"]
    seller_gain = change["seller"]["delta_one_each"]
    # Прибавка к полученной ренте минус изменение платежей другой стороне.
    return dict(buyer=(players - 1) * buyer_gain - seller_gain,
                seller=(players - 1) * seller_gain - buyer_gain)


def direct_free(s):
    """Прямые попадания на свободные активы без карт, при одном roll."""
    p = s["players"][s["me"]]
    cells = {}
    for a in range(1, 7):
        for b in range(1, 7):
            if p["jail"] > 1 and a != b:
                continue
            if not p["jail"] and s["doubles"] == 2 and a == b:
                continue
            j = (p["pos"] + a + b) % len(BOARD)
            if s["owners"][j] < 0 and BOARD[j].kind in ("lot", "station", "utility"):
                cells[j] = cells.get(j, 0) + 1
    return cells


def offer_scenarios(s, lot, buyer, buyer_delta, seller_delta):
    """Разница «покупатель минус продавец» при передаче актива вместо отказа."""
    seller = s["owners"][lot]
    sale = buyer_delta - seller_delta
    before = after = 0
    if not s["mortgaged"][lot]:
        if lot in STATIONS or lot in UTILITIES:
            change = network_change(s, lot, buyer)
            before = change["seller"]["before"]["per_hit"]
            after = change["buyer"]["after"]["per_hit"]
        else:
            before = s["rent"][lot]
            complete = all(j == lot or s["owners"][j] == buyer for j in GROUPS[BOARD[lot].group])
            after = BOARD[lot].base * (2 if complete else 1)
    # При отказе покупатель заплатил бы продавцу. При согласии — наоборот.
    return dict(buyer=buyer, seller=seller, now=sale, buyer_lands=sale + 2 * before,
                seller_lands=sale + 2 * after, buyer_avoids=before, seller_pays=after)


def market_view(s, actions):
    """Группы активов, доступные продавцы и наблюдения об их ценах."""
    data = {}
    me = s["me"]
    cards = s.get("memory", {}).get("opponents", {})
    for lot in actions.get("offer", {}).get("nominal_by_lot", {}):
        tile = BOARD[lot]
        seller = s["owners"][lot]
        facts = cards.get(seller, {})
        item = {"seller": seller}
        if tile.kind in ("station", "utility"):
            effect = network_change(s, lot, me)
            item["net_one_visit_each"] = network_income(s, effect)
            item.update(my_rate_after=effect["buyer"]["after"]["per_hit"],
                        my_one_each_gain=effect["buyer"]["delta_one_each"],
                        seller_one_each_change=effect["seller"]["delta_one_each"])
            if tile.kind == "station" and "station_prices" in facts:
                item["last_prices"] = facts["station_prices"]
        if lot in facts.get("my_last_offers", {}):
            item["my_previous"] = facts["my_last_offers"][lot]
        data[lot] = item
    return data


def street_growth(s, buyer, lot, price):
    """Что позволит завершённая улица, даже если денег на первый дом сейчас мало."""
    tile = BOARD[lot]
    group = GROUPS.get(tile.group, ())
    if tile.kind != "lot" or any(s["owners"][j] != buyer for j in group if j != lot):
        return None
    # Считаем немедленный выкуп залогов группы. В сценарии нет двойной уплаты процентов.
    redemption = sum(BOARD[j].mortgage + BOARD[j].interest for j in group if s["mortgaged"][j])
    free = s["players"][buyer]["cash"] - price - redemption
    other_credit = 0
    for j, owner in enumerate(s["owners"]):
        if owner != buyer or j in group or s["mortgaged"][j]:
            continue
        if not any(s["levels"][k] for k in GROUPS.get(BOARD[j].group, ())):
            other_credit += BOARD[j].mortgage
    return dict(lots=list(group), redemption=redemption, cash_after_redemption=free,
                first_house_shortfall=max(0, tile.build - free), mortgage_elsewhere=other_credit,
                houses_in_bank=s["stock"]["houses"], houses_for_three_each=3 * len(group),
                cost_three_each=3 * sum(BOARD[j].build for j in group),
                rent_three_each={j: BOARD[j].rents[3] for j in group})


def accept_terms(state):
    """Эффект именно исполнимого accept, даже если проверяли иную цену."""
    t = state["trade"]
    i = t["lot"]
    tile = BOARD[i]
    principal = tile.mortgage if state["mortgaged"][i] else 0
    interest = tile.interest if state["mortgaged"][i] else 0
    seller = t["to"] == state["me"]
    cash = state["players"][state["me"]]["cash"]
    book = tile.price - principal - interest
    result = dict(price=t["price"], cash_after=cash + t["price"] if seller else cash - t["price"] - interest,
                  capital_delta=t["price"] - book if seller else book - t["price"] - interest)
    result["buyer_gap_vs_reject"] = offer_scenarios(
        state, i, t["from"], book - t["price"] - interest, t["price"] - book)
    if seller:
        growth = street_growth(state, t["from"], i, t["price"])
        if growth:
            result["street_growth"] = growth
        gap = result.pop("buyer_gap_vs_reject")
        # Ответ на входящую заявку показываем с точки зрения владельца.
        result.update(owner_after=t["from"], my_rent_if_buyer_lands=0,
                      i_pay_if_i_land=gap["seller_pays"],
                      my_gap_change_if_i_land=-gap["seller_lands"])
        # Участки той улицы, которую продают, перестают быть доступны для стройки.
        sites = [j for j in state["build_sites"] if j not in GROUPS.get(tile.group, ())]
        result["my_sites_with_sale_money"] = [j for j in sites if BOARD[j].build <= result["cash_after"]]
        result["my_new_sites"] = [j for j in result["my_sites_with_sale_money"] if BOARD[j].build > cash]
        result["rent_here_lost"] = gap["buyer_avoids"]
    return result


def can_resell(s, buyer=None, lot=None):
    """Встречная цена относится к уже потраченной попытке."""
    if buyer is not None and lot is not None:
        if s.get("prior_sale_prices", {}).get(lot, {}).get(buyer) == 1 or s["players"][buyer]["cash"] < 1:
            return False
    if s["phase"] == "roll":
        return s["trades_left"] >= 2
    return (s["phase"] == "reply" and s["active"] == s["me"] == s["trade"]["from"]
            and s["trades_left"] >= 1)


def resale(s, purchase, buyer, price):
    """Гипотеза из двух сделок. Вторая сторона не давала обязательства купить."""
    me, lot = s["me"], purchase["lot"]
    if not can_resell(s) or purchase["buyer"] != me:
        raise ValueError("Для перепродажи нужны две сделки до броска, первая — покупка.")
    if s["mortgaged"][lot]:
        raise ValueError("Для перепродажи заложенного участка прежде нужно решить вопрос с банком.")
    if (buyer is None or buyer in (me, purchase["seller"]) or not 0 <= buyer < len(s["players"])
            or s["players"][buyer]["out"]):
        raise ValueError("resell_to — номер третьего активного игрока.")
    if price is None or not 1 <= price <= s["players"][buyer]["cash"]:
        raise ValueError("resell_price должна быть в пределах денег конечного покупателя.")
    if price >= s.get("prior_sale_prices", {}).get(lot, {}).get(buyer, price + 1):
        raise ValueError("Повторная продажа тому же игроку в этот ход требует снижения цены.")
    capital = {p["id"]: p["capital"] for p in s["players"] if not p["out"]}
    capital[purchase["seller"]] += purchase["seller_capital_delta"]
    capital[me] += price - purchase["price"]
    capital[buyer] += BOARD[lot].price - price
    return dict(resell_to=buyer, resell_price=price,
                if_refused=dict(keep_lot=lot, cash=purchase["buyer_cash"],
                                capital_delta=purchase["buyer_capital_delta"]),
                if_accepted=dict(cash=purchase["buyer_cash"] + price, profit=price - purchase["price"],
                                 capital_by_player=capital,
                                 lead=capital[me] - max(n for pid, n in capital.items() if pid != me)))
