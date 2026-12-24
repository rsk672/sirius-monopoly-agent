"""Выполняет поручения на продажу и пополнение запаса. Пустой план равен Scout."""

import engine
from engine import BOARD, GROUPS, STATIONS, UTILITIES

from .director import owns
from .scout import ScoutBot, opportunity


def market_type(g, me, other, i):
    if i in STATIONS:
        return "station"
    if i in UTILITIES:
        return "utility"
    if owns(g, me, i):
        return "break"
    if owns(g, other, i):
        return "finish"
    group = GROUPS[BOARD[i].group]
    if any(g.owners[j] == me and j != i for j in group):
        return "our_pair"
    if any(g.owners[j] == other for j in group):
        return "their_pair"
    return "single"


def valid(plan, aliases):
    limits = {
        "cash": (0, 20000),
        "last": (1, 100),
        "first": (1, 100),
        "early": (0, 1),
        "rank": (0, 2),
        "pace": (1, 3),
        "max_sales": (1, 28),
        "spread": (0, 500),
        "follow": (0, 1),
    }
    if type(plan) != dict:
        raise ValueError("object")
    for key, v in plan.items():
        if key in limits:
            if type(v) != int or not limits[key][0] <= v <= limits[key][1]:
                raise ValueError(key)
            continue
        if key not in ("ask", "source") or not isinstance(v, dict) or not set(v) <= set(aliases):
            raise ValueError(key)
        for tag, d in v.items():
            if not isinstance(d, dict):
                raise TypeError(f"Для {tag} ожидается словарь условий")
            for k, rate in d.items():
                if key == "ask":
                    if k not in (
                        "station",
                        "utility",
                        "finish",
                        "single",
                        "our_pair",
                        "their_pair",
                    ):
                        raise ValueError(k)
                    if (
                        type(rate) != list
                        or len(rate) != 2
                        or not all(type(a) == int for a in rate)
                        or not 100 <= rate[0] <= rate[1] <= 700
                    ):
                        raise ValueError(str(rate))
                else:
                    if k not in (
                        "open",
                        "pair",
                        "chain",
                        "finish",
                        "break",
                        "power",
                        "rail",
                    ):
                        raise ValueError(k)
                    if type(rate) != int or not 50 <= rate <= 300:
                        raise ValueError(str(rate))
    return plan


class MarketBot(ScoutBot):
    last_round = 100

    def __init__(self, rules, handles, aliases, plan):
        super().__init__(rules, handles, aliases)
        self.book = valid(plan, aliases)
        self.quoted = set()
        self.disposed = set()
        self.waiting = None
        self.last_turn = None
        self.in_turn = 0
        self.placed = []
        self.hits = []

    def choose_action(self, g):
        if self.waiting is not None:
            buyer, i, category, price = self.waiting
            if g.owners[i] == buyer:
                self.disposed.add(i)
                self.hits.append((g.round, i, self.handles[buyer], category, price))
            self.waiting = None
        return super().choose_action(g)

    def sales(self, g, p, i, counterparty=None):
        d = self.book
        if (
            g.round < d.get("first", 1)
            or g.round > d.get("last", self.last_round)
            or p.cash > d.get("cash", 20000)
        ):
            return
        if i in self.disposed or g.mortgaged[i] or owns(g, p.id, i):
            return
        price = BOARD[i].price
        for other in g.players:
            if other.id in (p.id, counterparty) or other.out or (other.id, i) in self.quoted:
                continue
            label = self.handles[other.id]
            category = market_type(g, p.id, other.id, i)
            band = d.get("ask", {}).get(label, {}).get(category)
            if band is None:
                continue
            low, high = band
            target = (price * high + (99 if low == high else 0)) // 100
            amount = min(target, other.cash)
            if amount * 100 < low * price or g.trade_blocked(p.id, i, amount, "sell", other.id):
                continue
            yield amount, other.id, category

    def sell(self, g, p):
        d = self.book
        if (
            not d.get("ask")
            or g.trade_count >= engine.TRADE_LIMIT
            or self.in_turn >= d.get("pace", 3)
            or len(self.disposed) >= d.get("max_sales", 28)
        ):
            return
        options = []
        for i in g.own_sale_lots(p):
            nominal = BOARD[i].price
            for price, buyer, k in self.sales(g, p, i):
                edge = price - nominal
                priority = (edge, price / nominal, -nominal)[d.get("rank", 0)]
                options.append((priority, edge, i, buyer, k, price))
        if not options:
            return
        _, _, i, buyer, k, price = max(options)
        self.waiting = (buyer, i, k, price)
        self.quoted.add((buyer, i))
        self.placed.append((g.round, i, self.handles[buyer], k, price))
        self.in_turn += 1
        return {"type": "sell", "lot": i, "buyer": buyer, "price": price}

    def source(self, g, p):
        d = self.book
        if not d.get("source") or g.trade_count >= engine.TRADE_LIMIT:
            return
        choices = []
        for i in g.sale_lots(p):
            if i in self.disposed or g.mortgaged[i]:
                continue
            seller = g.owners[i]
            name = self.handles[seller]
            k = opportunity(g, p.id, i)
            rate = d["source"].get(name, {}).get(k)
            if rate is None:
                continue
            nominal = BOARD[i].price
            price = nominal * rate // 100
            if (
                price > p.cash
                or price <= self.sent.get((seller, i), 0)
                or g.trade_blocked(seller, i, price)
            ):
                continue
            best = max((a for a, _, _ in self.sales(g, p, i, seller)), default=0)
            if d.get("follow") and best - price < nominal * d.get("spread", 0) / 100:
                continue
            choices.append((best - price, i, seller, price, k))
        if not choices:
            return
        _, i, seller, price, k = max(choices)
        self.sent[seller, i] = price
        self.pending = seller, i, price
        return {"type": "offer", "lot": i, "price": price}

    def trade(self, g, p):
        if g.round != self.last_turn:
            self.last_turn = g.round
            self.in_turn = 0
        if self.book.get("early"):
            action = self.sell(g, p)
            if action:
                return action
        action = super().trade(g, p)
        if action:
            return action
        if not self.book.get("early"):
            action = self.sell(g, p)
            if action:
                return action
        return self.source(g, p)
