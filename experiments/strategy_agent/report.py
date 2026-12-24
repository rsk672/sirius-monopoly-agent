"""Сводка и парный бутстрэп по CSV из benchmark. Каждая группа стартов сохраняет вес."""

import argparse
import csv
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean


def credit(row, player):
    return int(player in row["winner"]) / len(row["winner"])


def interval(strata):
    rng = random.Random(27723)
    samples = sorted(
        100 * sum(sum(rng.choices(h, k=len(h))) for h in strata) / sum(map(len, strata))
        for _ in range(5000)
    )
    return round(samples[125], 2), round(samples[-126], 2)


def compare(rows, rival, direct):
    groups = defaultdict(list)
    for row in rows:
        key = (row["pool"], row["seed"])
        if direct or row["mode"] in ("X", rival):
            groups[key].append(row)
    by_table = defaultdict(list)
    first = second = 0
    for (table, _), pair in groups.items():
        if len(pair) != 2:
            raise ValueError(f"Нет пары для {table}")
        if direct:
            a, b = pair
            if a["order"].translate(str.maketrans("XY", "YX")) != b["order"]:
                raise ValueError("Разная рассадка")
            x = sum(credit(r, "X") for r in pair)
            y = sum(credit(r, "Y") for r in pair)
        else:
            a, b = sorted(pair, key=lambda r: r["mode"])
            if a["order"] != b["order"] or {a["mode"], b["mode"]} != {"X", rival}:
                raise ValueError("Проверьте составы")
            x, y = credit(a, "X"), credit(b, "X")
        first += x
        second += y
        by_table[table].append((x - y) / (2 if direct else 1))
    n = len(groups) * (2 if direct else 1)
    print(f"X против {rival} за {n} игр на вариант. Победы {first:g} и {second:g}.")
    print(
        "Разница в п.п.",
        round(100 * (first - second) / n, 2),
        "95% интервал",
        interval(list(by_table.values())),
    )
    print("По составам", {p: round(100 * mean(d), 2) for p, d in by_table.items()})


def totals(rows):
    """По составу и варианту. Сделки считаются со стороны места X."""
    data = {}
    for r in rows:
        group = data.setdefault(r["pool"], {}).setdefault(
            r["mode"], {"games": 0, "wins": Counter(), "bought": 0, "sold": 0}
        )
        group["games"] += 1
        for letter in r["order"]:
            key = r["mode"] if letter == "X" else letter
            group["wins"][key] += credit(r, letter)
        for metric in ("bought", "sold"):
            group[metric] += int(r[metric])
    return data


def report(path):
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    print(path)
    if not rows:
        raise ValueError("Пустой файл")
    if all("Y" in row["order"] for row in rows):
        compare(rows, "Y", True)
        return totals(rows)
    if any(len(row["order"]) == 2 for row in rows):
        for table, methods in totals(rows).items():
            print(table, {m: result["wins"][m] for m, result in methods.items()})
        return totals(rows)
    wins = Counter()
    games = Counter()
    substitute_arena = any(row["mode"] == "A" for row in rows)
    for r in rows:
        for code in r["order"]:
            if code == "X":
                key = r["mode"]
            elif r["mode"] in ("-", "X"):
                key = "opponent_" + code if substitute_arena else code
            else:
                continue
            wins[key] += credit(r, code)
            games[key] += 1
    for code, n in games.items():
        print(f"{code}: {wins[code]:g}/{n} ({wins[code] / n:.2%})")
    for mode in ("Y", "Z"):
        compare(rows, mode, False)
    return totals(rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("files", type=Path, nargs="+")
    cli.add_argument("--out", type=Path, help="Сохранить сводную таблицу по составам в JSON")
    args = cli.parse_args()
    if args.out and args.out.exists():
        cli.error("Укажите новый путь для --out")
    data = {path.stem: report(path) for path in args.files}
    if args.out:
        args.out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
