"""Экономика поля. Только открытые данные и сценарии по запросу игрока."""

from engine import BOARD, GROUPS, STATIONS, UTILITIES


def trade_balance(s, lot, price, buyer, seller):
    """Деньги и капитал после сделки. Если есть залог, покупатель пока оставляет его."""
    tile = BOARD[lot]
    interest = tile.interest if s["mortgaged"][lot] else 0
    book = tile.price - (tile.mortgage + interest if s["mortgaged"][lot] else 0)
    return dict(
        buyer_cash=s["players"][buyer]["cash"] - price - interest,
        seller_cash=s["players"][seller]["cash"] + price,
        mortgage_interest=interest,
        buyer_capital_delta=book - price - interest,
        seller_capital_delta=price - book,
    )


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


def can_resell(s):
    """Остаётся ли у покупателя попытка продать участок в текущий ход?"""
    if s["phase"] == "roll":
        return s["trades_left"] >= 2
    return (s["phase"] == "reply" and s["active"] == s["me"] == s["trade"]["from"]
            and s["trades_left"] >= 1)
