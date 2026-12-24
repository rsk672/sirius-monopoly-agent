"""Контрольные стратегии поиска с тем же лимитом в шесть попыток."""

import random
from copy import deepcopy

from bots.strategy_agent import PROFILES

from .simulation import MARKET, chosen


def grid(t):
    types = ["single", "our_pair", "their_pair", "station", "utility"]
    actors = list(PROFILES[t]["names"].values())
    for lo, hi, cats in [
        (150, 150, ["single"]),
        (240, 240, ["single"]),
        (350, 350, ["single"]),
        (450, 450, types),
        (200, 450, ["single"]),
        (350, 550, types),
    ]:
        yield {"ask": {a: {c: [lo, hi] for c in cats} for a in actors}}


def estimate(t, classes, minimum, boost=1.0, fixed=False):
    ask = {}
    for label, record in MARKET[t]["demand"].items():
        user, cat = label.split("/")
        if cat not in classes:
            continue
        acceptable = [
            ((int(q) - 100) * sales / (offers + 3), int(q))
            for q, (sales, offers) in record.items()
            if sales >= 2 and int(q) >= minimum
        ]
        if not acceptable:
            continue
        _, best = max(acceptable)
        peak = min(700, round(best * boost))
        ask.setdefault(user, {})[cat] = [peak if fixed else min(minimum, peak), peak]
    return {"ask": ask} if ask else {}


def auto(t):
    basic = ["single", "our_pair", "their_pair", "utility"]
    for classes, cut, boost, fixed in [
        (basic, 150, 1, True),
        (["single"], 150, 1, False),
        (["single"], 200, 1.3, False),
        (basic + ["station"], 200, 1.3, False),
        (basic + ["station"], 250, 1.5, False),
    ]:
        yield estimate(t, classes, cut, boost, fixed)
    p = estimate(t, ["single"], 200, 1.2, False)
    if p:
        p.update(
            follow=1,
            spread=50,
            source={u: {"open": 115, "chain": 115} for u in PROFILES[t]["names"].values()},
        )
    yield p


def evolution(t, r, log):
    rng = random.Random(f"variants-{t}-{r}-{len(log)}")
    if len(log) == 1:
        return estimate(t, ["single"], 150, 1.1)
    if len(log) == 2:
        return estimate(t, ["single", "station", "utility"], 200, 1.25)
    plan = deepcopy(log[chosen(log)]["plan"])
    if not plan:
        plan = deepcopy(rng.choice(list(grid(t))))
    for _ in range(3):
        q = rng.randrange(5)
        if q == 0:
            plan["early"] = rng.choice([0, 1])
        elif q == 1:
            plan.update(
                rank=rng.randrange(3), last=rng.choice([20, 40, 70, 100]), pace=rng.randint(1, 3)
            )
        elif q == 2:
            plan.update(
                follow=1,
                spread=rng.choice([0, 50, 100]),
                source={
                    tag: {"open": rng.choice([100, 115, 150]), "chain": 100}
                    for tag in PROFILES[t]["names"].values()
                },
            )
        elif q == 3:
            label = rng.choice(list(PROFILES[t]["names"].values()))
            cat = rng.choice(["utility", "single", "station", "their_pair", "our_pair"])
            low = rng.choice([150, 200, 300, 400])
            plan.setdefault("ask", {}).setdefault(label, {})[cat] = [low, rng.randint(low, 600)]
        else:
            for d in plan.get("ask", {}).values():
                for cat in d:
                    lo, hi = d[cat]
                    hi = min(700, max(100, hi + rng.randint(-90, 125)))
                    d[cat] = [min(hi, max(100, lo + rng.randint(-80, 100))), hi]
    return plan
