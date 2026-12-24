"""Правила закупки у соперников по результатам пробных сделок."""

import engine
from engine import BOARD, GROUPS, STATIONS, UTILITIES

from .director import DirectorBot, order, owns

KINDS = ("rail", "finish", "break", "chain", "pair", "open", "power")
# Первая цена и потолок в процентах от номинала, затем приоритет покупки.
DEFAULT = {"rail": [150, 180, 90], "finish": [100, 100, 100], "break": [150, 200, 80]}


def opportunity(g, me, i):
    if i in STATIONS:
        return "rail"
    if i in UTILITIES:
        return "power"
    if owns(g, me, i):
        return "finish"
    if owns(g, g.owners[i], i):
        return "break"
    owners = [g.owners[j] for j in GROUPS[BOARD[i].group] if j != i]
    if -1 not in owners:
        return "chain"
    return "pair" if me in owners else "open"


def validate(rules, actors):
    if not isinstance(rules, dict) or not set(rules) <= set(actors) | {"*"}:
        raise ValueError("unknown counterpart")
    for settings in rules.values():
        if not isinstance(settings, dict) or not set(settings) <= set(KINDS):
            raise ValueError("unknown opportunity")
        for spec in settings.values():
            if spec == 0:
                continue
            if type(spec) != list or len(spec) != 3 or any(type(v) != int for v in spec):
                raise ValueError("expected [opening,ceiling,priority] or 0")
            a, b, c = spec
            if not (50 <= a <= b <= 300 and 1 <= c <= 150):
                raise ValueError("invalid limits")
    return rules


class ScoutBot(DirectorBot):
    """К общим правилам банка, долгов и аукционов добавляет предложения выкупа."""

    def __init__(self, rules, handles, aliases, reserve=0):
        super().__init__(reserve)
        self.rules = validate(rules, aliases)
        self.handles = handles

    def contract(self, name, kind):
        default = self.rules.get("*", {}).get(kind, DEFAULT.get(kind, 0))
        return self.rules.get(name, {}).get(kind, default)

    def trade(self, g, p):
        if g.trade_count >= engine.TRADE_LIMIT or g.round > engine.ROUND_LIMIT - 4:
            return
        candidates = []
        for i in g.sale_lots(p):
            seller = g.owners[i]
            name = self.handles.get(seller)
            kind = opportunity(g, p.id, i)
            offer = self.contract(name, kind)
            if not offer:
                continue
            # Для цепочки проверяем, разрешён ли выкуп остальных участков района.
            if kind == "chain" and not all(
                self.contract(self.handles.get(g.owners[j]), "finish")
                for j in GROUPS[BOARD[i].group]
                if j != i and g.owners[j] != p.id
            ):
                continue
            first, top, rank = offer
            t = BOARD[i]
            debt = t.mortgage + t.interest if g.mortgaged[i] else 0
            cap = t.price * top // 100
            previous = self.sent.get((seller, i), 0)
            price = (cap if previous else t.price * first // 100) - debt
            if price <= previous or g.trade_blocked(seller, i, price):
                continue
            amount = price + debt + self.reserve
            loan = None
            if p.cash < amount:
                if rank < 60:
                    continue
                loan = self.finance(g, p, amount)
                if not loan:
                    continue
            candidates.append((rank, -amount, i, price, cap, loan))
        if not candidates:
            return
        _, _, i, price, cap, loan = max(candidates)
        if loan:
            return loan
        seller = g.owners[i]
        self.sent[seller, i] = price
        self.pending = seller, i, cap
        return order("offer", i, price=price)
