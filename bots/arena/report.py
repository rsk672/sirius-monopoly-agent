"""Собирает автономную HTML-страницу из файлов одного парного эксперимента."""

import argparse
import csv
from collections import Counter
from math import sqrt
from pathlib import Path
from statistics import median

from .bench import POOLS

TITLE = {
    "arena": "Arena · полная версия",
    "value": "Только оценка позиции и откликов",
    "cem": "После обучения по победам (CEM)",
    "capital_cem": "CEM с капиталом вместо оценки",
    "no_station_offers": "Без заявок на выкуп станций",
    "no_offers": "Без своих заявок на выкуп",
}
CSS = """
*{box-sizing:border-box}
body{margin:0 auto;max-width:1060px;padding:4vw 4vw 6vw;background:white;color:#142e39;font:17px/1.45 system-ui,sans-serif;font-variant-numeric:tabular-nums}
h1,h2,h3,p{margin:0}h1{font-size:clamp(30px,5vw,47px);letter-spacing:-.04em;line-height:1.13}
h2{font-size:24px;letter-spacing:-.025em;margin:28px 0 12px}
h3{font-size:17px;margin:0 0 14px}p,small{color:#4b606a}
p{margin-top:8px}small{display:block;font-size:14px}
label{cursor:pointer;display:inline-block;font-size:16px;padding:10px 20px;margin:24px 6px 0 0;background:#e8f0f3;border-radius:4px}
input{position:absolute;opacity:0}
input:checked+label{background:#153947;color:white}input:focus-visible+label{outline:3px solid #08a68b}
section{display:none}header{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:22px;border-block:1px solid #c5d4db;padding:18px 0}
header b{font-size:32px;letter-spacing:-.03em}header div:first-child b{color:#006956}
.row{display:grid;grid-template-columns:1fr 1.15fr 78px;align-items:center;gap:14px;margin:12px 0}
.row b{text-align:right}.bar{height:17px;background:#edf2f4;position:relative}
.bar i{display:block;height:100%;background:#60849a}
.bar i.lead{background:#00846c}
.bar em{position:absolute;top:7px;border-top:3px solid #122631;height:0}
.bar em:before,.bar em:after{content:'';position:absolute;top:-6px;background:#122631;width:2px;height:9px}
.bar em:after{right:0}
footer{padding-top:15px;margin-top:22px;border-top:1px solid #c5d4db}
@media(max-width:680px){.row{grid-template-columns:1fr 66px;gap:5px;font-size:15px}.bar{grid-area:2/1/2/3}.row b{grid-area:1/2}header b{font-size:23px}label{padding:9px 14px;margin-right:3px}small{font-size:13px}}
@media print{body{padding:0;font-size:15px}label, input{display:none}section{display:block;break-inside:avoid}section+section{break-before:page}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""


def percent(x):
    return f"{x:.1%}".replace(".", ",")


def bar(name, wins, n, lead=False, ci=False):
    p = wins / n
    whisker = ""
    if ci:
        # 95% Wilson по отдельному составу, при отсутствии ничьих.
        z = 1.96
        center = (p + z * z / (2 * n)) / (1 + z * z / n)
        d = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        whisker = f'<em style="left:{(center - d) * 100:.3f}%;width:{200 * d:.3f}%"></em>'
    color = "lead" if lead else ""
    return f'<div class="row"><span>{name}</span><div class="bar" title="{wins:g} / {n}"><i class="{color}" style="width:{100 * p:.3f}%"></i>{whisker}</div><b>{percent(p)}</b></div>'


def load(folder):
    tables = {}
    schedule = None
    for name in TITLE:
        path = folder / (name + ".csv")
        if not path.exists():
            continue
        with path.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        if any(r["pool"] not in POOLS for r in rows):
            raise ValueError(f"Неизвестный состав в {path}")
        keys = {(r["pool"], int(r["seed"])): (r["seat"], r["lineup"]) for r in rows}
        if not rows or len(keys) != len(rows) or (schedule is not None and keys != schedule):
            raise ValueError(f"Пустая таблица, дубли или другое расписание в {path}")
        schedule = keys
        tables[name] = rows
    if "arena" not in tables:
        raise ValueError("Нужен файл arena.csv")
    return tables


def panel(pool, tables):
    rows = [r for r in tables["arena"] if r["pool"] == pool]
    n = len(rows)
    wins = Counter()
    ties = False
    for r in rows:
        names = r["winner"].split()
        ties |= len(names) > 1
        for name in names:
            wins[name] += 1 / len(names)
    rate = wins["candidate"] / n
    cpu = median(float(r["cpu_ms"]) for r in rows)
    last = sum(r["winner"] == "candidate" and r["end"] == "survival" for r in rows)
    by_capital = sum(r["winner"] == "candidate" and r["end"] != "survival" for r in rows)
    draws = sum("candidate" in r["winner"].split() and len(r["winner"].split()) > 1 for r in rows)
    station_shift = sum(int(r["peak_stations"]) == 4 for r in rows)
    deals = sum(int(r["deals"]) for r in rows) / n
    title = " · ".join(b.title() for b in POOLS[pool])
    html = f"""<section class="{pool}"><h2>{title}</h2>
    <header>
    <div><small>Победы Arena</small><b>{percent(rate)}</b><small>{wins["candidate"]:g} очков за {n} партий</small></div>
    <div><small>Среднее место</small><b>{sum(int(r["place"]) for r in rows) / n:.2f}</b><small>из четырёх</small></div>
    <div><small>Время CPU</small><b>{cpu:.1f} мс</b><small>медиана за партию¹</small></div>
    </header><h2>Кто выиграл партии</h2>"""
    for b in ["candidate", *dict.fromkeys(POOLS[pool])]:
        label = "Arena" if b == "candidate" else b.title()
        html += bar(label + " · " + f"{wins[b]:g}", wins[b], n, b == "candidate", not ties)
    html += (
        "<small>"
        + (
            "При ничьей очко делится поровну."
            if ties
            else "Чёрные отрезки показывают 95%-е интервалы Уилсона для долей побед."
        )
        + "</small>"
    )
    html += "<h2>Как меняется доля побед Arena</h2>"
    for version, table in tables.items():
        total = sum(float(r["win"]) for r in table if r["pool"] == pool)
        html += bar(TITLE[version], total, n, version == "arena")
    html += f"""<p>В каждой строке те же {n} стартов, места и соперники. При отключении собственных заявок бот продолжает отвечать на чужие предложения.</p>
    <h2>Что происходило в игре</h2>
    <p>Arena собрал все четыре станции в {station_shift} из {n} партий. Среднее число сделок по его инициативе за партию — {deals:.1f}. Побед после выбывания соперников — {last}, по капиталу — {by_capital}. Разделил первое место в {draws} партиях.</p>
    <footer><small>¹ Суммарное процессорное время действий Arena вместе с применением хода в движке. Время других игроков исключено. Все стратегии локальные. Результаты относятся к этому составу и версии правил.</small></footer></section>"""
    return html


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    tables = load(folder)
    pools = sorted({r["pool"] for r in tables["arena"]})
    switches = "".join(f"#p{p}:checked~.{p}{{display:block}}" for p in pools)
    buttons = "".join(
        f'<input type="radio" name="pool" id="p{p}" {"checked" if p == pools[0] else ""}><label for="p{p}">Состав {p}</label>'
        for p in pools
    )
    panels = "".join(panel(p, tables) for p in pools)
    out = folder / "report.html"
    out.write_text(
        f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Arena · результаты</title><style>{CSS}{switches}</style>
    <body><h1>Arena против алгоритмических ботов</h1>
    <p>Один обученный бот и три соперника. Каждый состав сыграл свою серию партий.</p>
    {buttons}{panels}</body></html>""",
        encoding="utf-8",
    )
    print(out)


if __name__ == "__main__":
    main()
