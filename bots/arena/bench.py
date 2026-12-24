"""Матчи на одинаковых сидах. Запуск из корня: python -m bots.arena.bench --help"""

import argparse
import csv
import random
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import median

from bots.bots import BotConfig, bot_step
from engine import STATIONS, Game
from logs import AuctionLog, PurchaseLog, RentPaymentLog, UnsoldLotLog

POOLS = {
    "A": ("experienced", "math", "hunter"),
    "B": ("hunter", "smart", "build"),
    "C": ("experienced", "math", "smart"),
}


def seats(pool, seed, code):
    lineup = list(POOLS[pool])
    random.Random(f"order-{pool}-{seed}").shuffle(lineup)
    lineup.insert(seed % 4, code)
    return lineup


def play(job):
    pool, seed, code, params = job
    if code != "arena":
        raise ValueError("Стенд сравнивает версии ArenaBot.")
    lineup = seats(pool, seed, code)
    i = seed % 4
    players = [
        BotConfig("candidate" if s == i else f"{b}_{s}", b, params if i == s else {}).create(
            s, seed
        )
        for s, b in enumerate(lineup)
    ]
    auction = None
    won = over = own = own_over = 0
    rent = peak_stations = extra_cost = 0

    def track(event):
        nonlocal auction, won, over, own, own_over, rent, peak_stations, extra_cost
        if isinstance(event, RentPaymentLog) and event.to.id == i:
            rent += event.cost
        if isinstance(event, PurchaseLog) and event.player.id == i:
            peak_stations = max(peak_stations, sum(g.owners[j] == i for j in STATIONS))
        if isinstance(event, AuctionLog):
            auction = (event.player.id, event.player.cash, event.lot.price)
        if isinstance(event, UnsoldLotLog):
            auction = None
        if isinstance(event, PurchaseLog) and auction:
            initiator, cash, price = auction
            if event.player.id == i:
                won += 1
                over += event.cost > price
                if initiator == i and cash >= price:
                    own += 1
                    own_over += event.cost > price
                    extra_cost += max(0, event.cost - price)
            auction = None

    g = Game(players, seed, record=False, logger=track)
    calls = actions = built = offered = accepted = back = 0
    prev = deal_owner = None
    total_ms = max_ms = 0.0
    start = time.perf_counter()
    while g.phase != "end":
        actions += 1
        if actions > 50000:
            raise RuntimeError(f"Проверить зацикливание на {seed}")
        actor = g.actor.id
        tic = time.process_time_ns() if actor == i else 0
        a = bot_step(g)
        kind = a["type"]
        if actor == i:
            elapsed_ms = (time.process_time_ns() - tic) / 1e6
            total_ms += elapsed_ms
            max_ms = max(max_ms, elapsed_ms)
            calls += 1
            built += kind == "build"
            offered += kind in ("offer", "sell")
            back += int(kind == "redeem" and prev == ("mortgage", a.get("lot")))
            prev = kind, a.get("lot")
        else:
            prev = None
        if kind in ("offer", "sell"):
            deal_owner = actor
        if kind == "accept" and deal_owner == i:
            accepted += 1
    elapsed = time.perf_counter() - start
    me = players[i]
    place = (
        len(players) - list(g.bankruptcies).index(i)
        if me.out
        else 1 + sum(not p.out and g.worth(p) > g.worth(me) for p in players)
    )
    winners = [lineup[k] if k != i else "candidate" for k in g.winner_ids]
    return {
        "pool": pool,
        "seed": seed,
        "seat": i,
        "code": code,
        "lineup": " ".join(lineup),
        "win": int(i in g.winner_ids) / len(g.winner_ids),
        "place": place,
        "winner": " ".join(winners),
        "rounds": g.round,
        "end": g.end_type,
        "cash": me.cash,
        "capital": g.worth(me),
        "bankrupt": int(me.out),
        "builds": built,
        "offers": offered,
        "deals": accepted,
        "auction_wins": won,
        "over": over,
        "own_wins": own,
        "own_over": own_over,
        "extra_cost": extra_cost,
        "peak_stations": peak_stations,
        "rent": rent,
        "reversals": back,
        "decisions": calls,
        "actions": actions,
        "cpu_ms": round(total_ms, 3),
        "max_ms": round(max_ms, 4),
        "seconds": round(elapsed, 4),
    }


def report(rows):
    for pool in sorted({r["pool"] for r in rows}):
        rr = [r for r in rows if r["pool"] == pool]

        def avg(col, rr=rr):
            return sum(float(r[col]) for r in rr) / len(rr)

        print(
            pool,
            len(rr),
            f"wins {avg('win'):.1%} place {avg('place'):.2f} "
            f"offers {avg('offers'):.1f} deals {avg('deals'):.2f} builds {avg('builds'):.1f} "
            f"cpu {median(float(r['cpu_ms']) for r in rr):.1f} ms/game",
            flush=True,
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--pools", default="AB")
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--games", type=int, required=True, help="на один состав")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument(
        "--no-trade", action="store_true", help="Отключить инициативные предложения о покупке."
    )
    parser.add_argument(
        "--no-station-offers",
        action="store_true",
        help="Отключить только инициативный выкуп станций.",
    )
    args = parser.parse_args(argv)
    if (
        args.games <= 0
        or args.workers <= 0
        or not args.pools
        or not set(args.pools) <= POOLS.keys()
        or len(set(args.pools)) != len(args.pools)
    ):
        parser.error("Проверьте число партий, процессы и составы.")
    params = {"model_path": args.model} if args.model else {}
    if args.no_station_offers:
        params["station_offers"] = False
    if args.no_trade:
        params["trade"] = False
    jobs = [
        (pool, seed, "arena", params)
        for seed in range(args.start, args.start + args.games)
        for pool in args.pools
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with (
        args.out.open("x", encoding="utf-8", newline="") as f,
        ProcessPoolExecutor(args.workers) as workers,
    ):
        for r in workers.map(play, jobs):
            if not rows:
                writer = csv.DictWriter(f, fieldnames=r.keys())
                writer.writeheader()
            writer.writerow(r)
            rows.append(r)
            f.flush()
    report(rows)


if __name__ == "__main__":
    main()
