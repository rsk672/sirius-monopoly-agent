"""Валидация архивных кандидатов и новых результатов поиска на отдельных стартах."""

import argparse
import json
from multiprocessing import get_context
from pathlib import Path
from statistics import mean

from bots.strategy_agent import PROFILES
from bots.strategy_agent.market import valid

from .benchmark import make_game, seats
from .simulation import ROOT, TABLES

PAIRS = {"EM": "XEM", "EB": "XEMB", "MB": "XEMB", "EA": "XAE", "MA": "XAMB", "BA": "XAMB"}


def evaluate(job):
    table, seed, order, plan = job
    g = make_game(order, seed, 100)
    me = g.players[order.index("X")]
    me.strategy.prepare(g, me, table, plan)
    if "Y" in order:
        other = g.players[order.index("Y")]
        other.strategy.prepare(g, other, table, {})
    for _ in range(80000):
        if g.phase == "end":
            winners = [order[i] for i in g.winner_ids]
            return (int("X" in winners) - int("Y" in winners)) / len(winners)
        action = g.actor.choose_action(g)
        if not g.apply(action):
            raise ValueError(seed, order, action)
    raise RuntimeError(seed, order)


def validate_candidate(pool, table, plan):
    valid(plan, PROFILES[table]["names"].values())
    start = 41100000 + 10000 * TABLES.index(table)
    solo = [(table, seed, order, plan) for seed, order in seats(table, 120, start, training=True)]
    direct = []
    for j, (pair, room) in enumerate(PAIRS.items()):
        if room != table:
            continue
        for seed, order in seats("XY" + pair, 48, 41200000 + 10000 * j, training=True):
            for seating in (order, order.translate(str.maketrans("XY", "YX"))):
                direct.append((table, seed, seating, plan))
    score = mean(pool.map(evaluate, solo, chunksize=3))
    gap = mean(pool.map(evaluate, direct, chunksize=3))
    return {"total": round(score + gap, 8), "solo": score, "head": gap, "plan": plan}


def select(library, group):
    allowed = {"anchor", "auto", group}
    candidates = [
        r for r in library if any(label.split("-")[0] in allowed for label in r["candidates"])
    ]
    return max(candidates, key=lambda r: (r["total"], r["solo"]))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--table", choices=TABLES, default="XAMB")
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument(
        "--add", type=Path, action="append", default=[], help="История из search --out"
    )
    cli.add_argument(
        "--out", type=Path, required=True, help="Новый файл с оценками и отобранными планами"
    )
    args = cli.parse_args()
    if args.out.exists():
        cli.error("Укажите новый путь для --out")
    archive = json.loads((ROOT / "selection.json").read_text(encoding="utf-8"))
    candidates = list(archive[args.table]["library"])
    for i, path in enumerate(args.add):
        report = json.loads(path.read_text(encoding="utf-8"))
        if report["table"] != args.table or report["mode"] not in ("live", "auto", "evo", "replay"):
            cli.error(f"Проверьте состав и метод в {path}")
        group = {"live": "study", "replay": "study"}.get(report["mode"], report["mode"])
        plan = report["trials"][report["chosen"]]["plan"]
        candidates.append({"candidates": [f"{group}-new-{i}"], "plan": plan})
    library = []
    with get_context("spawn").Pool(args.workers) as pool:
        for record in candidates:
            scores = validate_candidate(pool, args.table, record["plan"])
            library.append(dict(candidates=record["candidates"], **scores))
            print(record["candidates"], scores["total"], flush=True)
    results = {
        "table": args.table,
        "library": library,
        "hybrid": select(library, "study"),
        "numeric": select(library, "evo"),
    }
    args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print("Sonnet", results["hybrid"]["candidates"], "Автоподбор", results["numeric"]["candidates"])


if __name__ == "__main__":
    main()
