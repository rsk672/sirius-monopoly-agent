"""Обратная связь для поиска. Модель получает только сводку законченных партий."""

import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from bots.strategy_agent.market import market_type
from engine import BOARD, STATIONS

from .benchmark import make_game, seats

ROOT = Path(__file__).parent
TABLES = ("XEM", "XEMB", "XAE", "XAMB")
MARKET = json.loads((ROOT / "market.json").read_text(encoding="utf-8"))


def chosen(history):
    """При равных победах предпочитаем лучшее место, затем меньше оферт."""

    def key(i):
        result = history[i]["result"]
        return result["wins"], -result["place"], -result["offers"]

    return max(range(len(history)), key=key)


def place(game, me):
    live = [game.worth(p) for p in game.players if not p.out]
    if me.out:
        return len(game.players) - list(game.bankruptcies).index(me.id)
    value = game.worth(me)
    return 1 + sum(v > value for v in live) + (live.count(value) - 1) / 2


def play_trial(job):
    table, seed, order, plan = job
    g = make_game(order, seed, 100)
    x = order.index("X")
    me = g.players[x]
    me.strategy.prepare(g, me, table, plan)
    names = me.strategy.player.handles
    bought = offers = stations = houses = 0
    sales = defaultdict(Counter)
    pending = None
    for _ in range(80000):
        if g.phase == "end":
            break
        a = g.actor.choose_action(g)
        if g.actor.id == x and a["type"] == "roll":
            stations = max(stations, sum(g.owners[i] == x for i in STATIONS))
            houses = max(houses, sum(n for n, owner in zip(g.levels, g.owners) if owner == x))
        if g.actor.id == x and a["type"] == "sell":
            buyer, lot = a["buyer"], a["lot"]
            pending = names[buyer] + "/" + market_type(g, x, buyer, lot)
            sales[pending]["offered"] += 1
            offers += 1
        if g.phase == "reply":
            if a["type"] == "accept":
                if g.trade["from"] == x:
                    bought += 1
                elif pending:
                    sales[pending]["sold"] += 1
                    sales[pending]["premium"] += g.trade["price"] - BOARD[g.trade["lot"]].price
            pending = None
        if not g.apply(a):
            raise ValueError(seed, order, g.phase, a)
    else:
        raise RuntimeError("Превышен лимит действий", seed, order)
    return {
        "score": int(x in g.winner_ids) / len(g.winner_ids),
        "place": place(g, me),
        "offers": offers,
        "bought": bought,
        "rails": stations,
        "houses": houses,
        "sales": dict(sales),
    }


def summarize(rows, base):
    """Сравниваем с базой на тех же стартах и с той же рассадкой."""

    def avg(field):
        return round(mean(r[field] for r in rows), 3)

    sales = defaultdict(Counter)
    for row in rows:
        for label, metrics in row["sales"].items():
            sales[label].update(metrics)
    delta = [r["score"] - b["score"] for r, b in zip(rows, base, strict=True)]
    return {
        "wins": sum(r["score"] for r in rows),
        "improved": sum(x > 0 for x in delta),
        "worsened": sum(x < 0 for x in delta),
        "place": avg("place"),
        "offers": avg("offers"),
        "bought": avg("bought"),
        "peaks": [avg("rails"), avg("houses")],
        "sales": dict(sales),
    }


def simulate(pool, table, plan, start, count=48):
    offset = TABLES.index(table) * 10000
    jobs = [
        (table, seed, order, plan)
        for seed, order in seats(table, count, start + offset, training=True)
    ]
    return pool.map(play_trial, jobs, chunksize=2)
