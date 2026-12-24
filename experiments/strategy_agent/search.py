"""Поиск торговой стратегии. По умолчанию воспроизводит записанные гипотезы без сети."""

import argparse
import json
from multiprocessing import get_context
from pathlib import Path

from bots.strategy_agent import PROFILES
from bots.strategy_agent.market import valid

from .control import auto, evolution
from .simulation import MARKET, ROOT, TABLES, chosen, simulate, summarize


def observation(table, history, blind=False):
    earlier = []
    for trial in history[1:]:
        item = {"plan": trial["plan"]}
        if not blind:
            item["result"] = trial["result"]
        earlier.append(item)
    return {
        "scout": MARKET[table],
        "played": history[0]["result"],
        "earlier": earlier,
        "games_per_test": 48,
        "remaining": 7 - len(history),
    }


def propose(args, history, router):
    t = args.table
    n = len(history) - 1
    if args.plan:
        if n:
            return None
        return {"plan": json.loads(args.plan.read_text(encoding="utf-8")), "reason": "Свой план"}
    if args.mode == "replay":
        saved = json.loads((ROOT / "trials.json").read_text(encoding="utf-8"))[t]
        return saved[n + 1] if n + 1 < len(saved) else None
    if args.mode == "auto":
        return {"plan": list(auto(t))[n], "reason": "Оценка спроса"}
    if args.mode == "evo":
        return {"plan": evolution(t, args.fit, history), "reason": "Эволюционный поиск"}
    reply = router.propose(observation(t, history, args.blind))
    if reply.get("tool") == "stop":
        print(reply.get("reason", "Остановка"))
        return None
    if reply.get("tool") != "simulate":
        raise ValueError("Разрешены только simulate и stop")
    if reply["plan"] in [item["plan"] for item in history]:
        raise ValueError("Повторный план")
    return {"plan": reply["plan"], "reason": str(reply.get("reason", ""))[:500]}


def search(args, pool, router=None):
    base = simulate(pool, args.table, {}, args.seed)
    history = []
    for i in range(7):
        trial = propose(args, history, router) if i else {"plan": {}, "reason": "База Scout"}
        if trial is None:
            break
        plan = valid(trial["plan"], PROFILES[args.table]["names"].values())
        rows = simulate(pool, args.table, plan, args.seed) if plan else base
        result = summarize(rows, base)
        history.append({"plan": plan, "reason": trial["reason"], "result": result})
        print(f"{i}. {result['wins']:g}/48. {trial['reason']}", flush=True)
        if args.out:
            report = {
                "table": args.table,
                "mode": "custom" if args.plan else args.mode,
                "start": args.seed,
                "fit": args.fit,
                "blind": args.blind,
                "chosen": chosen(history),
                "spent_usd": router.spent if router else 0,
                "trials": history,
            }
            args.out.write_text(
                json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
    top = chosen(history)
    print(f"Лучший на тренировочных стартах — вариант {top}")
    print(json.dumps(history[top]["plan"], indent=2))
    return history


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--table", choices=TABLES, default="XAMB")
    group = cli.add_mutually_exclusive_group()
    group.add_argument("--mode", choices=["replay", "auto", "evo", "live"], default="replay")
    group.add_argument("--plan", type=Path, help="Проверить отдельный JSON")
    cli.add_argument("--fit", type=int, choices=range(4), default=1)
    cli.add_argument("--seed", type=int, help="Начало блока сидов, до смещения состава")
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--blind", action="store_true", help="Скрыть промежуточные оценки от LLM")
    cli.add_argument("--budget", type=float, help="Бюджет live на запуск в долларах")
    cli.add_argument("--out", type=Path, help="Новый файл для истории эксперимента")
    args = cli.parse_args()
    if args.out and args.out.exists():
        cli.error("Для --out нужен новый путь, чтобы сохранить предыдущий результат")
    if args.mode != "live" and (args.budget is not None or args.blind):
        cli.error("--budget и --blind применяются только с --mode live")
    if args.seed is None:
        args.seed = 32000000 + 100000 * args.fit
    router = None
    if args.mode == "live":
        if not args.budget or not 0 < args.budget <= 1 or not args.out:
            cli.error("Укажите --budget в пределах (0, 1] и --out")
        from .openrouter import Router

        router = Router(args.budget, args.blind)
    print("Состав", args.table, PROFILES[args.table]["names"])
    with get_context("spawn").Pool(args.workers) as pool:
        search(args, pool, router)


if __name__ == "__main__":
    main()
