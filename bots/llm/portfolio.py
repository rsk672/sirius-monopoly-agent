"""Компактное представление рынка. Только наблюдения, без выбора цены или хода."""

from bots.llm.state import completes_street
from bots.llm.tools import _risk
from engine import BOARD, GROUPS, STATIONS


def market(s):
    me = s["me"]
    lines = []
    for group in GROUPS.values():
        for p in s["players"]:
            if p["out"]:
                continue
            missing = [i for i in group if s["owners"][i] != p["id"]]
            if len(missing) != 1:
                continue
            lot = missing[0]
            owner = s["owners"][lot]
            who = "мне" if p["id"] == me else f"P{p['id']}"
            source = "свободно" if owner < 0 else ("у меня" if owner == me else f"у P{owner}")
            lines.append(f"{who} нужен №{lot} ({source})")
    return "Последний участок до стройки с учётом возможных залогов: " + ", ".join(lines) if lines else ""


def refusals(s):
    """Показываем, когда за один участок уже предлагали больше."""
    memory = s.get("memory", {})
    lines = []
    for other, card in memory.get("opponents", {}).items():
        facts = card.get("last_plot", {})
        if facts:
            counts = [facts.get(k, 0) for k in ("accept", "reject", "counter")]
            lines.append(
                f"P{other}, ответы при продаже последнего участка улицы (да/нет/встречная): {counts}"
            )
        if card.get("station_prices"):
            prices = card["station_prices"]
            lines.append(
                f"P{other} по станциям: продал за {prices.get('sold', '?')}, "
                f"просил {prices.get('asked', '?')}, отверг {prices.get('refused', '?')}"
            )
    offers = [r for r in memory.get("declined", ()) if r["my_action"] == "offer"]
    if offers:
        lines.append(
            "Мои отклонённые заявки №участка:лучшая цена×число отказов "
            + " ".join(f"{r['lot']}:{r['price']}×{r['times']}" for r in offers)
        )
    return "\n".join(lines)


def liquidity(s, options):
    me = s["me"]
    p = s["players"][me]
    other_rent = {}
    for step in range(2, 13):
        i = (p["pos"] + step) % len(BOARD)
        if s["owners"][i] not in (-1, me) and s["rent"][i]:
            other_rent[i] = s["rent"][i]
    risk = _risk(s, p["cash"])
    reserve = sum(options.get("mortgage", {}).get("lot_to_bank_amount", {}).values())
    text = f"У меня {p['cash']} наличными. Доступные залоги сейчас дают ещё {reserve}."
    if other_rent:
        text += f" Чужая рента впереди (2–12 клеток, до изменения поля): {other_rent}."
    text += f" Для прямых платежей при броске может понадобиться до {risk['max_needed']} без учёта карт."
    return text


def picture(s, options):
    parts = [market(s)]
    if s["phase"] == "roll":
        parts += [liquidity(s, options), refusals(s)]
        active = [i for i in STATIONS if s["owners"][i] == s["me"] and not s["mortgaged"][i]]
        lines = [i for i in STATIONS if i in options.get("offer", {}).get("price_by_lot", {})]
        parts.append(f"Активны мои станции {active}. Можно выкупить у игроков {lines}.")
    return "\n".join(text for text in parts if text)


def receipts(s, options, history):
    """Разделяем завершённые сделки, текущую цену и возможные последствия."""
    me = s["me"]
    lines = []
    if s["phase"] == "reply":
        t = s["trade"]
        lot, buyer, seller, price = t["lot"], t["from"], t["to"], t["price"]
        lines.append(
            f"Сейчас P{seller} владеет №{lot}. При accept P{buyer} получает №{lot}, "
            f"P{seller} получает {price}. При reject собственник остаётся прежним."
        )
        if "counter" in options:
            lines.append(
                f"counter — обязательство продать №{lot} по новой цене. "
                f"Если P{buyer} согласится, он станет владельцем сразу, второго подтверждения нет."
            )
        if completes_street(s, buyer, lot):
            ids = GROUPS[BOARD[lot].group]
            lines.append(
                f"После продажи у P{buyer} вся улица {list(ids)}. После снятия залогов и строительства "
                f"по три дома рента составит {[BOARD[i].rents[3] for i in ids]} за попадание."
            )
    if s["phase"] == "roll" and ("sell" in options or "offer" in options):
        if s.get("memory"):
            closed = [t for t in history if t["type"] == "accept" and me in (t["seller"], t["buyer"])]
            for t in closed[-2:]:
                lines.append(
                    f"Сделка закрыта в раунде {t['round']}. P{t['seller']} продал №{t['lot']} "
                    f"игроку P{t['buyer']} за {t['price']}."
                )
        if "sell" in options:
            lines.append(
                "sell начинает новую продажу. Любой указанный покупатель может принять её сразу. "
                "Перед перепродажей сравни выручку с ценой приобретения и будущей рентой покупателя."
            )
    return "\n".join(lines)
