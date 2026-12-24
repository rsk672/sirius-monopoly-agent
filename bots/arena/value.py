"""Общая для обучения и игры оценка позиции. Денежная единица — 100."""

from functools import lru_cache

from engine import BOARD, GROUPS, STATIONS, UTILITIES

DISTRICTS = (*GROUPS.values(), STATIONS, UTILITIES)
INDEX = {j: k for k, group in enumerate(DISTRICTS) for j in group}
NAMES = [
    "cash",
    "liquid_cash",
    "estate",
    "deeds",
    "pledged",
    "pair",
    "complete",
    "open_group",
    "buildings",
    "rent",
    "station",
    "station_rent",
    "utility",
    "cheap_build",
    "block",
    "income_base",
] + [f"district_{k}" for k in GROUPS]


# Представление участка: -1 чужой или свободный, -2 в залоге, 0..5 уровень.
@lru_cache(maxsize=16384)
def describe(k, state):
    lots = DISTRICTS[k]
    x = [0.0] * len(NAMES)
    n = sum(level != -1 for level in state)
    if n == 0:
        return tuple(x)
    full = n == len(lots)
    if k < len(GROUPS):
        x[5] = float(n == 2 and not full)
        x[6] = float(full)
        x[7] = float(full and -2 not in state)
        x[13] = full * 100 / BOARD[lots[0]].build
        x[14] = float(n == 1 and len(lots) == 2)
        x[16 + k] = n / len(lots)
    for lot, level in zip(lots, state):
        if level == -1:
            continue
        t = BOARD[lot]
        debt = t.mortgage + t.interest if level == -2 else 0
        x[2] += (t.price + max(level, 0) * t.build - debt) / 100
        x[3] += 1
        x[4] += level == -2
        if t.kind == "station":
            x[10] += 1
            if level >= 0:
                x[11] += (25, 50, 100, 200)[n - 1] / 100
        elif t.kind == "utility":
            x[12] += 1
        elif level >= 0:
            x[8] += level
            x[9] += (t.rents[level] if level else 0) / 100
            x[15] += t.base / 10
    return tuple(x)


def encode(owners, levels, mortgaged, player):
    return [
        tuple(-1 if owners[j] != player else -2 if mortgaged[j] else levels[j] for j in district)
        for district in DISTRICTS
    ]


def features(cash, districts):
    x = [0.0] * len(NAMES)
    x[0] = cash / 100
    x[1] = min(cash, 250) / 100
    for k, state in enumerate(districts):
        v = describe(k, state)
        for i, a in enumerate(v):
            x[i] += a
    return x


def purchase_features(game):
    """Только открытые сведения на момент решения до начала аукциона."""
    p = game.actor
    j = p.pos
    group = DISTRICTS[INDEX[j]]
    opponents = [q for q in game.players if q.id != p.id and not q.out]
    return {
        "bias": 1,
        "price": BOARD[j].price / 200,
        "cash": min(p.cash / 1000, 3),
        "station": int(BOARD[j].kind == "station"),
        "utility": int(BOARD[j].kind == "utility"),
        "our_share": sum(game.owners[t] == p.id for t in group),
        "highest_share": max(sum(game.owners[t] == q.id for t in group) for q in opponents),
        "rivals": sum(q.cash >= BOARD[j].price for q in opponents),
        "early": int(game.round <= 5),
        "blocked": int(p.cash - BOARD[j].price < 200),
        "stations_owned": sum(game.owners[t] == p.id for t in STATIONS),
    }
