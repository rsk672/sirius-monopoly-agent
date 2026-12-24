"""Игрок на одну партию. Методы используют только публичное состояние."""

from dataclasses import dataclass

from engine import BOARD, GROUPS, STATIONS, UTILITIES

DEEDS = tuple(i for i, t in enumerate(BOARD) if t.kind in ("lot", "station", "utility"))


@dataclass(frozen=True)
class Plan:
    loan: int = 2  # 0 без кредита, 1 стройка, 2 также покупки
    buy: int = 100  # потолок за обычную улицу, %
    develop: int = 5  # уровень застройки
    bid_rail: int = 360  # отдельное поручение по аукциону


def owns(g, who, i):
    group = GROUPS.get(BOARD[i].group)
    return bool(group) and all(j == i or g.owners[j] == who for j in group)


def block(g, me, i):
    others = {g.owners[j] for j in GROUPS.get(BOARD[i].group, ()) if i != j}
    return len(others) == 1 and me not in others and -1 not in others


def service(g, me, i):
    if i in STATIONS:
        return 25 * 2 ** sum(g.owners[j] == me for j in STATIONS if j != i)
    if i in UTILITIES:
        return 70 if any(g.owners[j] == me for j in UTILITIES if j != i) else 28
    return BOARD[i].base * (2 if owns(g, me, i) else 1)


def order(kind, i=None, **params):
    if i is not None:
        params["lot"] = i
    return dict(type=kind, **params)


class DirectorBot:
    def __init__(self, reserve=0, **config):
        self.plan = Plan(**config)
        self.reserve = reserve or 0
        self.sent = {}
        self.pending = None
        self.bid = None

    def choose_action(self, g):
        """Движок вызывает нас и в чужой ход — например, на торгах или при получении предложения."""
        p = g.actor
        if g.phase == "auction":
            a = g.auction
            if a is not self.bid:
                self.bid = a
                self.cap = min(p.cash, self.price(g, p, a["lot"]))
            if self.cap > a["bid"]:
                return order("bid", amount=min(a["bid"] + 10, self.cap))
            return order("pass")
        if g.phase == "debt":
            options = g.bank_options()
            for kind in ("mortgage", "sell_building", "sell_group"):
                if options[kind]:
                    i = min(options[kind], key=lambda j: g.rent(j) / options[kind][j])
                    return order(kind, i)
        if g.phase == "transfer":
            i = g.trade["lot"]
            return order("redeem", i) if i in g.bank_options()["redeem"] else order("keep_mortgage")
        if g.phase == "reply":
            t = g.trade
            if t["from"] != p.id:
                return order("reject")
            i = t["lot"]
            cap = self.price(g, p, i)
            if self.pending and self.pending[:2] == (t["to"], i):
                cap = self.pending[2]
            if g.mortgaged[i]:
                cap -= BOARD[i].mortgage + BOARD[i].interest
            return order("accept" if t["price"] <= cap else "reject")
        self.pending = None
        if g.phase == "buy":
            i = p.pos
            cost = BOARD[i].price
            if cost <= self.price(g, p, i):
                if p.cash >= cost:
                    return order("buy")
                if self.plan.loan >= 2:
                    action = self.finance(g, p, cost)
                    if action:
                        return action
            return order("auction")
        return self.roll(g, p)

    def price(self, g, p, i):
        t = BOARD[i]
        if i in STATIONS:
            return self.plan.bid_rail
        if i in UTILITIES:
            return 195
        if owns(g, p.id, i):
            return 2 * t.price + 100
        if block(g, p.id, i):
            return int(1.6 * t.price) + 20
        return t.price * self.plan.buy // 100

    def finance(self, g, p, cost):
        """Сначала проверить, хватит ли всей суммы, потом закладывать по одному."""
        options = g.bank_options()["mortgage"]
        available = [i for i in options if not owns(g, p.id, i) and service(g, p.id, i) < 85]
        if available and p.cash + sum(options[i] for i in available) >= cost:
            i = min(available, key=lambda j: service(g, p.id, j) / options[j])
            return order("mortgage", i)

    def build(self, g, p):
        for i in g.bank_options()["redeem"]:
            if owns(g, p.id, i):
                return order("redeem", i)
        sites = [i for i in g.build_sites(p) if g.levels[i] < self.plan.develop]
        if sites:

            def value(i):
                t = BOARD[i]
                return (t.rents[g.levels[i] + 1] - g.rent(i)) / t.build

            i = max(sites, key=value)
            if BOARD[i].build <= p.cash:
                return order("build", i)
            if self.plan.loan and g.levels[i] < 3:
                return self.finance(g, p, BOARD[i].build)

    def trade(self, g, p):
        raise NotImplementedError

    def roll(self, g, p):
        """Одно действие за вызов. После каждого действия движок обновит поле."""
        action = self.build(g, p) or self.trade(g, p)
        if action:
            return action
        options = g.bank_options()["redeem"]
        if options:
            best = max(options, key=lambda i: service(g, p.id, i) / options[i])
            if p.cash >= options[best] + self.reserve:
                return order("redeem", best)
        if (
            p.jail
            and any(g.owners[i] < 0 for i in DEEDS)
            and not any(g.levels[i] and g.owners[i] != p.id for i in DEEDS)
        ):
            if p.tokens:
                return order("release")
            if p.cash >= 50:
                return order("bail")
        return order("roll")
