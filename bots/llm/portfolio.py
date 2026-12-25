"""Компактное представление рынка. Только наблюдения, без выбора цены или хода."""

from bots.llm.economy import network_change, trade_balance
from bots.llm.tools import _risk
from engine import BOARD, GROUPS, STATIONS, UTILITIES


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


def purchase_outcomes(s, prices):
    """Каждая заявка рассматривается отдельно, от текущего состава группы."""
    groups = {i: ids for ids in (*GROUPS.values(), STATIONS, UTILITIES) for i in ids}
    rows = []
    for lot in prices:
        ids = groups[lot]
        missing = [i for i in ids if i != lot and s["owners"][i] != s["me"]]
        after = "+".join(map(str, missing)) or "комплект"
        rows.append(f"{lot}({BOARD[lot].price})→{after}")
    return "Покупка (номинал) → чего ещё будет не хватать в группе: " + ", ".join(rows)


def development(s, options):
    """Бюджет для уже собранных улиц. Выбор улицы и действий остаётся за игроком."""
    me = s["me"]
    cash = s["players"][me]["cash"]
    bank = options.get("mortgage", {}).get("lot_to_bank_amount", {})
    lines = []
    for ids in GROUPS.values():
        if not all(s["owners"][i] == me for i in ids):
            continue
        houses = sum(max(0, 3 - s["levels"][i]) for i in ids)
        if not houses:
            continue
        liens = {i: BOARD[i].mortgage + BOARD[i].interest for i in ids if s["mortgaged"][i]}
        cost = BOARD[ids[0]].build
        left = cash - sum(liens.values())
        outside = sum(amount for i, amount in bank.items() if i not in ids)
        rents = [BOARD[i].rents[3] for i in ids]
        lock = f"Стройку блокирует залог. Выкуп redeem (номер:цена) {liens}." if liens else "Без залогов."
        lines.append(
            f"Улица {list(ids)} уже вся твоя. {lock} После выкупа и одного build останется {left - cost}. "
            f"До трёх домов на каждом осталось построить {houses} за {houses * cost}, "
            f"остаток с учётом выкупа {left - houses * cost}, рента за попадание {rents}. "
            f"У банка {s['stock']['houses']} домов. Залоги вне улицы могут дать ещё {outside}."
        )
    return "\n".join(lines)


def picture(s, options):
    parts = [market(s)]
    if s["phase"] == "roll":
        parts += [liquidity(s, options), refusals(s), development(s, options)]
    return "\n".join(text for text in parts if text)


def trade_receipt(s, options, history):
    """Сравнение с отказом для обеих сторон. Цену и решение выбирает модель."""
    t = s["trade"]
    lot, buyer, seller, price = t["lot"], t["from"], t["to"], t["price"]
    tile = BOARD[lot]
    cash = trade_balance(s, lot, price, buyer, seller)
    role = "покупаешь" if s["me"] == buyer else "продаёшь"
    lines = [
        f"Ты {role} №{lot}. Сейчас P{seller} владеет №{lot}. При accept P{buyer} получает №{lot}, "
        f"P{seller} получает {price}. При reject ничего не меняется.",
        f"Цена {price} — это {price / tile.price:.0%} от номинала {tile.price}.",
        f"Покупатель P{buyer}: останется {cash['buyer_cash']}, изменение капитала {cash['buyer_capital_delta']:+}. "
        f"Продавец P{seller}: наличных будет {cash['seller_cash']}, изменение капитала {cash['seller_capital_delta']:+}.",
    ]
    if s["mortgaged"][lot]:
        lines.append(f"При сохранении залога. Проценты покупателя {tile.interest} уже учтены.")
    if tile.kind == "lot":
        ids = GROUPS[tile.group]
        count = sum(s["owners"][j] == buyer for j in ids) + 1
        if count == len(ids):
            redeem = sum(BOARD[j].mortgage + BOARD[j].interest for j in ids if s["mortgaged"][j])
            free = s["players"][buyer]["cash"] - price - redeem
            lines.append(
                f"После покупки у P{buyer} вся улица {list(ids)}. После выкупа залогов останется {free}. "
                f"Дом стоит {tile.build}, в банке {s['stock']['houses']}. По три на каждом участке "
                f"стоят {3 * len(ids) * tile.build}, рента за попадание {[BOARD[j].rents[3] for j in ids]}."
            )
        else:
            lines.append(f"У P{buyer} будет {count}/{len(ids)} участков. Строить здесь пока нельзя.")
    else:
        network = network_change(s, lot, buyer)["buyer"]
        before, after = network["before"], network["after"]
        unit = "станций" if lot in STATIONS else "коммунальных предприятий"
        basis = "" if lot in STATIONS else " при броске 7"
        lines.append(
            f"У P{buyer} {unit} {before['count']} → {after['count']}. "
            f"Рента на каждой активной клетке сети{basis} {before['per_hit']} → {after['per_hit']}. "
            f"Активных после сделки {after['active']}."
        )
    if s.get("memory"):
        last = next((h for h in reversed(history) if h["lot"] == lot and h["type"] == "accept"), None)
        if last and last["buyer"] == seller:
            lines.append(f"В раунде {last['round']} P{seller} купил №{lot} за {last['price']}. "
                         f"Разница цен при продаже сейчас {price - last['price']:+}.")
    if "counter" in options:
        if tile.kind == "lot" and all(s["owners"][i] == seller for i in GROUPS[tile.group]):
            lines.append("При продаже теряешь полную улицу и возможность её застроить.")
        lines.append(
            "Сначала реши, хочешь ли расстаться с участком. Чтобы сохранить его, выбери reject. "
            "counter — согласие продать по новой цене. Если её примут, второго подтверждения нет. "
            "Что ты сможешь сделать с выручкой и что получит покупатель?"
        )
    return lines


def receipts(s, options, history):
    """Разделяем завершённые сделки, текущую цену и возможные последствия."""
    me = s["me"]
    if s["phase"] == "reply":
        return "\n".join(trade_receipt(s, options, history))
    lines = []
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
