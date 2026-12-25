"""Текст запроса Receipt. Выбор команды и вызовы инструментов находятся в agent.py."""

import json

from engine import BOARD, GROUPS
from bots.llm import portfolio
from bots.llm.state import FIELDS, completes_street
from bots.llm.strategy import TARGETS

DEFAULT_STYLE = (
    "Играй от владения. Собирай активы у банка и удерживай их: каждый участок оставляет тебе "
    "шанс на стройку и закрывает этот шанс другим. Цель — доходная улица или сеть, а не "
    "наличные и не количество сделок.\n\n"
    "Сначала покупай доступные клетки у банка. Торгуйся на аукционах, особенно за части твоих "
    "групп, станции и блокирующие участки. Держи хотя бы одну станцию. Защита от ренты на "
    "всём поле ценнее разового дохода. При нехватке денег используй залог — он сохраняет "
    "владение.\n\n"
    "Ты продавец. Если деньги прямо сейчас не нужны для собственной стройки или спасения от "
    "банкротства, предпочитай reject. Раздавая по одному «лишнему» участку, теряешь целые "
    "группы. Станции и блоки особенно ценны. Защити их даже при щедром предложении. Counter "
    "продаст актив без второго подтверждения.\n\n"
    "Ты покупатель. Проявляй инициативу, если видишь путь к регулярной ренте. В начале "
    "выгодно выкупить одиночную долю по разумной цене, пока продавец ещё не держит последний "
    "участок. Если соперник требует огромную премию, спокойно откажись и продолжай собирать "
    "свободное. Смотри на разницу в капитале — твоя переплата обогащает конкурента. Дорогая "
    "покупка имеет смысл только при быстрой окупаемости. Не меняй цель ради случайного "
    "предложения.\n\n"
    "На собранной улице застраивай участки до броска. Стремись быстро выйти на три дома на "
    "каждом, затем на отели. Учитывай фактическую угрозу ренты и доступные залоги. В конце "
    "сравнивай капитал и оставшееся время. Нет хороших вложений — roll."
)

RULES = (
    "Играешь в Монополию. Победа: выжить одному либо иметь наибольший капитал в конце. "
    "Покупка по номиналу сохраняет капитал, переплата уменьшает его. Полная улица "
    "без залогов позволяет строить равномерно, в том числе несколько раз до броска. "
    "Сравни ренту на 3 домах с ценой строительства. Стоит вложиться до броска, "
    "не забывая про деньги на ближайшую ренту. Залог даёт наличные, отключая ренту. "
    "Станции без домов, рента каждой при 1/2/3/4 равна 25/50/100/200. "
    "Контроль последнего участка защищает от дорогих попаданий. "
    "Готов ли ты ради разовой выручки дать им строить? При плохой сделке reject "
    "завершает переговоры, а counter могут сразу принять. "
    "После отказов смени цель или предложи действительно другую цену. "
    "Один ответ JSON. action — допустимое действие или вызов расчёта. "
    "Цены и номера целые. why — один короткий факт."
)


def brief(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def actions(s, options):
    lines = []
    for kind, limits in options.items():
        fields = ",".join(FIELDS.get(kind, ()))
        if kind == "build":
            value = {i: (BOARD[i].build, BOARD[i].rents[s["levels"][i] + 1]) for i in limits["lots"]}
            desc = "участок:[цена,новая рента] " + brief(value)
        elif kind == "offer":
            desc = "купить у владельца, lot:[min,max] " + brief(limits["price_by_lot"])
        elif kind == "sell":
            desc = "продать lot:{buyer:предел цены} " + brief(limits["max_price_by_lot_then_buyer"])
        elif kind == "limit":
            desc = "потолок торгов, автоматический шаг 10, границы " + brief(limits["amount"])
        elif kind == "counter":
            desc = "продать по своей цене, если её примут. Границы " + brief(limits["price"])
        elif "lot_to_bank_amount" in limits:
            desc = "lot:сумма " + brief(limits["lot_to_bank_amount"])
        else:
            desc = {
                "auction": "отдать на аукцион",
                "roll": "бросить кубики",
                "release": "карта выхода",
                "bail": "выйти за деньги",
            }.get(kind, "")
        lines.append(f"{kind}({fields}) {desc}")
    return "\n".join(lines)


def ledger(s, options):
    """По каждой группе отдельно показываем владельцев и доступные покупки."""
    lines = ["Состав групп. В скобках номинал. Звезда означает залог."]
    offers = options.get("offer", {}).get("price_by_lot", {})
    for ids in TARGETS.values():
        if not ids:
            continue
        parts = []
        for i in ids:
            owner = s["owners"][i]
            who = "свободно" if owner < 0 else ("моё" if owner == s["me"] else "P" + str(owner))
            mark = "*" if s["mortgaged"][i] else ""
            rent = f" рента {s['rent'][i]}" if s["rent"][i] else ""
            houses = f" ур.{s['levels'][i]}" if s["levels"][i] else ""
            parts.append(f"{i}({BOARD[i].price}){mark} {who}{houses}{rent}")
        mine = sum(s["owners"][i] == s["me"] for i in ids)
        tile = BOARD[ids[0]]
        if tile.kind == "lot":
            label = f"дом {tile.build}, 3 дома от {min(BOARD[i].rents[3] for i in ids)}"
        else:
            label = "станции" if tile.kind == "station" else "коммунальные"
        lines.append(f"{label} у меня {mine}/{len(ids)}: " + ", ".join(parts))
    if "offer" in options:
        lines.append(f"Для offer действительны только эти номера: {sorted(offers)}.")
    return "\n".join(lines)


def position(s, options):
    me = s["me"]
    mine = s["players"][me]
    mem = s.get("memory", {})
    focus = mem.get("strategy", {})
    lines = [
        f"Раунд {s['round']}/{s['limit']}. Ты игрок {me}. Фаза {s['phase']}.",
        "Игроки: id/клетка/наличные/капитал/тюрьма",
        " ".join(
            "/".join(str(p[k]) for k in ("id", "pos", "cash", "capital", "jail"))
            for p in s["players"]
            if not p["out"]
        ),
        ledger(s, options),
    ]
    if focus.get("target"):
        target = focus["target"]
        lines.append("Прежняя цель " + target)
        ids = TARGETS.get(target)
        if ids:
            missing = [i for i in ids if s["owners"][i] != me]
            lines.append(f"Сейчас для этой цели недостаёт {missing}." if missing else "Цель уже собрана.")
    if focus.get("last_responses"):
        lines.append("Ответы по цели " + brief(focus["last_responses"]))
    if mem.get("last_reply"):
        lines.append("Переговоры " + brief(mem["last_reply"]))
    if s["phase"] in ("buy", "auction"):
        lot = mine["pos"] if s["phase"] == "buy" else s["auction"]["lot"]
        lines.append(f"Участок №{lot}, номинал {BOARD[lot].price}.")
        if s["phase"] == "auction":
            lines.append("Сейчас ставка " + str(s["auction"]["bid"]))
    elif s["phase"] == "debt":
        lines.append("Долг " + brief(s["debt"]))
    if "sell" in options:
        ends = [
            (i, b)
            for i, players in options["sell"]["max_price_by_lot_then_buyer"].items()
            for b in players
            if completes_street(s, b, i)
        ]
        if ends:
            lines.append("Продажа даст полную улицу [lot,buyer] " + brief(ends))
    if "offer" in options:
        lines.append(portfolio.purchase_outcomes(s, options["offer"]["price_by_lot"]))
    lines.append("Допустимые действия\n" + actions(s, options))
    if s["phase"] == "roll":
        lines.append(
            "До броска можно провести несколько сделок и строек подряд без потери хода. "
            "Бросок закрывает это окно. Для выкупа не надо стоять на участке. "
            "Приоритет — доход до следующего попадания. Что можно сделать уже сейчас? "
            "Для выкупа у другого игрока выбери offer. Сравни цену с номиналом и затратами на дома. "
            "Сверь номер участка с offer, после отказа пересмотри цену или объект. "
            "Если полезных действий нет, roll."
        )
        if "build" in options:
            lines.append(
                "Уже разрешено строить сейчас. Сравни прирост ренты с расходами и риском ожидания."
            )
    if (
        s["phase"] == "reply"
        and me == s["trade"]["to"]
        and completes_street(s, s["trade"]["from"], s["trade"]["lot"])
    ):
        lines.append(
            "Последний участок: counter тоже разрешает покупателю строить, если он примет. "
            "Удержать блок можно через reject."
        )
    return "\n".join(lines)


def lot_context(s, options):
    """Что изменится для каждого игрока, если он получит свободный участок."""
    player = s["players"][s["me"]]
    lot = player["pos"] if s["phase"] == "buy" else s["auction"]["lot"]
    lines = []
    if s["phase"] == "buy":
        missing = BOARD[lot].price - player["cash"]
        if missing > 0:
            lines.append(f"До покупки по номиналу не хватает {missing}.")
            if "mortgage" in options:
                lines.append("Залог доступен до решения о покупке. Он отключит ренту заложенного поля.")
        lines.append("Выручку за свободный участок на аукционе получает банк.")
    for other in s["players"]:
        if other["out"] or not completes_street(s, other["id"], lot):
            continue
        ids = GROUPS[BOARD[lot].group]
        who = "тебе" if other["id"] == s["me"] else f"игроку {other['id']}"
        pledge = sum(BOARD[i].mortgage + BOARD[i].interest for i in ids if s["mortgaged"][i])
        lines.append(
            f"Участок №{lot} даст {who} полную улицу {list(ids)}. "
            f"У покупателя сейчас {other['cash']}. Выкуп залогов группы стоит {pledge}. "
            f"По три дома на каждом участке стоят {sum(3 * BOARD[i].build for i in ids)}, "
            f"тогда рента по участкам {[BOARD[i].rents[3] for i in ids]}. "
            "Оцени возможность стройки после оплаты и цену риска, если уступишь."
        )
    return "\n".join(lines)


def messages(s, options, history, review):
    """Текст игрока остаётся в сообщении пользователя, даже если он заменяет стиль."""
    view = position(s, options) + "\n" + portfolio.picture(s, options)
    if s["phase"] in ("buy", "auction"):
        view += "\n" + lot_context(s, options)
        view += (
            "\nОтказ на аукционе окончателен. Учитывай цену, при которой ещё выгодно помешать стройке."
        )
    if s["phase"] == "roll":
        view += (
            "\nМаксимум offer — все доступные деньги, это не оценка актива. Номинал заложенного участка завышает его ценность. "
            "Прежде чем повышать цену, проверь, что покупка действительно закроет группу. "
            "Встречная цена продавца лишь его пожелание. Сравни переплату с будущей рентой. "
            "Если прежнюю заявку уже отклонили, что изменилось? "
            "Когда не видишь выгодной сделки или стройки, roll сохраняет капитал и даёт шанс купить у банка."
        )
    view += "\n" + portfolio.receipts(s, options, history)
    if review:
        view += (
            "\ntarget — твоя цель, номера группы через +, capital или keep. Уточни её при смене ситуации."
        )
    view += "\nНенужные целые поля заполни нулями. Деньги выбирай в указанных границах."
    style = DEFAULT_STYLE
    if "_style" in s:
        style = ""
        if s["_style"]:
            view += "\nСтиль игры по выбору игрока: " + s["_style"]
    return [dict(role="system", content=RULES + " " + style), dict(role="user", content=view)]
