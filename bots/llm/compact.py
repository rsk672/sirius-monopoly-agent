"""Короткий цикл. Тот же движок, публичная информация и проверка хода через resolve."""

import json

from bots.llm import openrouter, tools
from bots.llm.diagnostics import ModelError, safe_text
from bots.llm.state import FIELDS, completes_street, resolve
from bots.llm.strategy import TARGETS
from engine import BOARD, GROUPS, STATIONS, UTILITIES

STYLES = {
    "portfolio": (
        "Заработай на сети четырёх станций. Инициируй выкуп станций у соперников, пока они продают. "
        "Сохрани ресурс на блокировку чужой стройки. Подбирай участки ДО того, как они станут последними. "
        "Покупка у банка ценнее переплаты за чужой актив. Защищай блоки и сеть. "
        "При закрытом рынке собирай ренту и держи капитал. Полная улица — повод сразу строить."
    ),
    "discipline": (
        "Пытайся рано собрать станции через сделки. Сохраняй деньги на движение и стройку. "
        "Учитывай общую переплату и ренту до конца партии. Отказ продавца — сигнал о его целях. "
        "Для новой попытки нужен повод. Когда рынок закрыт, ходи, получай ренту. "
        "Препятствуй стройке соперников, превращай доход от сети в дома на своей улице."
    ),
    "campaign": (
        "В начале постарайся выкупить у других игроков все четыре станции. "
        "Они приносят больше вместе. Успей договориться, пока хозяева готовы продать. "
        "Защищай сеть и не отдавай ключ к чужой застройке ради быстрой прибыли. "
        "На доходы сети собери доступную улицу и развивай её до высокой ренты. "
        "Если реализовать первый план нельзя, используй любую другую возможность начать стройку."
    ),
    "race": (
        "План победы: раньше других получи постоянную ренту. Выкупай станции, "
        "особенно недостающие, пока их готовы продать. Параллельно собирай одну "
        "реально доступную улицу. Участок, блокирующий чужую стройку, выгодно удерживать. "
        "При закрытии своей улицы быстро строй до высокой ренты. Залог второстепенного "
        "актива может профинансировать решающую покупку или дома."
    ),
    "initiative": (
        "Заработай на сети станций, выкупая их у игроков до того, как цена вырастет. "
        "Одновременно собери одну доступную улицу. После сбора сети ищи следующую "
        "выгодную стройку. Защищай свои блокирующие участки: дать другому монополию "
        "ради наличных почти всегда хуже, даже если денег на дома у него пока нет."
    ),
    "growth": (
        "План победы — первым получить улицу с высокой рентой. Выкупай её у игроков, "
        "начиная с тех, кто может отказаться продать последний участок. Строй сейчас, "
        "пока враги рядом. Станции и ненужные участки — источник денег и обменов. "
        "Отказ выгоднее продажи, дающей сопернику монополию, если ты сам не выигрываешь гонку."
    ),
    "network": (
        "Перехвати станции, пока их ещё продают. Не жди четвёртой, если уже можешь "
        "собрать и застроить улицу. После сети превращай ренту в дома. "
        "Заранее купи участок, который потом будет трудно выкупить."
    ),
    "builder": (
        "Опереди соперников со стройкой. Ищи дешёвую полную улицу и торгуйся за "
        "недостающие участки, пока продавцы не осознали их ценность. При отказах "
        "сравни альтернативную улицу. Станции дают доход, но дома приоритетнее."
    ),
}

# Один и тот же текст для проверки эффекта истории сделок.
STYLES["receipt"] = STYLES["portfolio"]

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


def street_info(s, lot, buyer, price):
    """Факты о полном комплекте. Здесь нет правил выбора цены или хода."""
    if not completes_street(s, buyer, lot):
        return None
    ids = GROUPS[BOARD[lot].group]
    redeem = sum(BOARD[i].mortgage + BOARD[i].interest for i in ids if s["mortgaged"][i])
    return dict(
        buyer=buyer,
        street=ids,
        cash_after_price_and_redemption=s["players"][buyer]["cash"] - price - redeem,
        cost_of_three_each=sum(3 * BOARD[i].build for i in ids),
        rent_with_three_each=[BOARD[i].rents[3] for i in ids],
    )


def board(s):
    """Строка на район. Свойства карты берём из текущего конфига."""
    lines = []
    for group in (*GROUPS.values(), STATIONS, UTILITIES):
        cells = []
        for i in group:
            player = s["owners"][i]
            owner = "-" if player < 0 else str(player)
            mark = "*" if s["mortgaged"][i] else ""
            cells.append(f"{i}/{owner}{mark}/{BOARD[i].price}/{s['rent'][i]}")
        tile = BOARD[group[0]]
        desc = (
            f"дом {tile.build}, рента 3 домов {min(BOARD[i].rents[3] for i in group)}+"
            if tile.kind == "lot"
            else tile.kind
        )
        lines.append(" ".join(cells) + " | " + desc)
    return "\n".join(lines)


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
            desc = "встречная цена в границах " + brief(limits["price"])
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


def ownership(s, options):
    """Различай уже купленное, свободное и то, что можно выкупить у игроков."""
    offers = options.get("offer", {}).get("price_by_lot", {})
    lines = ["Факт владения по каждой группе. Я = твоя собственность. Остальное тебе не принадлежит."]
    for key, ids in TARGETS.items():
        if not ids:
            continue
        parts = []
        for i in ids:
            owner = s["owners"][i]
            who = "свободно" if owner < 0 else ("Я" if owner == s["me"] else f"игрок{owner}")
            parts.append(f"{i}={who}" + ("(можно выкупить)" if i in offers else ""))
        lines.append(key + " " + " ".join(parts))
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
            parts.append(f"{i}({BOARD[i].price}){mark} {who}{rent}")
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


def station_summary(s, options):
    """Показываем эффект масштаба и факты торгов, не назначая цену."""
    me = s["me"]
    owned = [i for i in STATIONS if s["owners"][i] == me]
    others = [i for i in STATIONS if s["owners"][i] not in (me, -1)]
    free = [i for i in STATIONS if s["owners"][i] == -1]
    lines = [
        f"Станции. Мои {owned}, у других {others}, свободны {free}.",
        (
            "Сумма за одно попадание на каждую активную станцию без залогов при владении "
            "одной/двумя/тремя/четырьмя: 25/100/300/800. Это сценарий, не гарантия."
        ),
    ]
    cards = s.get("memory", {}).get("opponents", {})
    for lot in others:
        owner = s["owners"][lot]
        card = cards.get(owner, {})
        prev = card.get("my_last_offers", {}).get(lot)
        if prev:
            lines.append(f"P{owner} ответил на мою цену за {lot}: {brief(prev)}")
    available = options.get("offer", {}).get("price_by_lot", {})
    lots = [i for i in others if i in available]
    if lots:
        lines.append(
            f"Станции для offer прямо сейчас: {lots}. Реши, сколько выгодно "
            "дать сверх номинала с учётом роста ренты всей сети. При отказе "
            "попробуй существенное улучшение цены, если оно окупится. "
            "Отсутствие денег можно решить залогом непрофильного участка."
        )
    if s["phase"] == "reply" and s["trade"]["lot"] in owned:
        lines.append("У тебя хотят купить станцию. Учти потерю дохода остальных станций.")
    return "\n".join(lines)


def position(s, options, active=False, race=False):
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
        "Группы: lot/владелец(- свободно,* залог)/номинал/рента",
        board(s),
    ]
    if race:
        lines[-2:] = [ledger(s, options)]
    if focus.get("target"):
        lines.append("Прежняя цель " + str(focus["target"]) + ". " + str(focus.get("thesis", "")))
    if focus.get("last_responses"):
        lines.append("Ответы по цели " + brief(focus["last_responses"]))
    if mem.get("last_reply"):
        lines.append(
            "Переговоры "
            + brief(
                {k: v for k, v in mem["last_reply"].items() if k in ("lot", "price", "counter", "actual")}
            )
        )
    if s["phase"] == "reply":
        t = s["trade"]
        role = "Ты покупаешь" if me == t["from"] else "Ты продаёшь"
        lines.append(f"{role} №{t['lot']} за {t['price']}. Покупатель {t['from']}, продавец {t['to']}.")
        unlock = street_info(s, t["lot"], t["from"], t["price"])
        if unlock:
            lines.append("Эта сделка даёт покупателю всю улицу! " + brief(unlock))
    elif s["phase"] in ("buy", "auction"):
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
        ends = [i for i in options["offer"]["price_by_lot"] if completes_street(s, me, i)]
        if ends:
            lines.append("Покупка даст тебе полную улицу " + brief(ends))
    lines.append("Допустимые действия\n" + actions(s, options))
    if race and s["phase"] == "roll":
        lines.append(
            "До броска можно провести несколько сделок и строек подряд без потери хода. "
            "Бросок закрывает это окно. Для выкупа не надо стоять на участке. "
            "Приоритет — доход до следующего попадания. Что можно сделать уже сейчас? "
            "Для выкупа у другого игрока выбери offer. Предложи ему причину согласиться. "
            "Сверь номер участка с offer, после отказа пересмотри цену или объект. "
            "Если полезных действий нет, roll."
        )
        if "build" in options:
            lines.append(
                "Уже разрешено строить сейчас. Сравни прирост ренты с расходами и риском ожидания."
            )
    if (
        race
        and s["phase"] == "reply"
        and me == s["trade"]["to"]
        and completes_street(s, s["trade"]["from"], s["trade"]["lot"])
    ):
        lines.append(
            "Последний участок: counter тоже разрешает покупателю строить, если он примет. "
            "Удержать блок можно через reject."
        )
    if active:
        if s["phase"] == "roll":
            lines.append(ownership(s, options))
            lines.append(
                "Сейчас инвестиционная фаза. Стройка и переговоры не тратят бросок. "
                "На участке стоять не нужно. После roll инвестиционное окно закроется. "
                "Какой актив выгоднее приобрести до движения? offer — купить у соперника "
                "по своей цене. Для важного участка сравни премию к номиналу с будущей "
                "рентой. Если средства есть, инициируй сделку или строй. "
                "При отказе смени объект или цену с учётом ответа. "
                "Если выгодных вложений нет, roll. Получить ренту можно и в тюрьме."
            )
        if s["phase"] == "reply":
            lot = s["trade"]["lot"]
            lines.append(ownership(s, options))
            if me == s["trade"]["to"] and completes_street(s, s["trade"]["from"], lot):
                lines.append(
                    "Ты отдаёшь блокирующий участок. Покупатель сможет строить. "
                    "Отложить сделку = reject. С большой встречной ценой тоже могут согласиться."
                )
    return "\n".join(lines)


def output_schema(options, queries, review, active=False):
    """Поле action задаёт тип. Числа модель выбирает сама."""
    props = {"action": dict(type="string", enum=[*options, *queries])}
    fields = {k for a in options for k in FIELDS.get(a, ())}
    for params in queries.values():
        fields.update(params)
    for k in sorted(fields):
        props[k] = {"type": "integer"}
    if review:
        focus = {"type": "string", "enum": [*TARGETS, "keep"]}
        props = {"target": focus, **props} if active else {**props, "target": focus}
    props["why"] = {"type": "string"}
    return dict(type="object", properties=props, additionalProperties=False, required=list(props))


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


def negotiation_context(s, options):
    """Напоминаем об отказах и возможной ренте на ближайшем броске."""
    me = s["me"]
    player = s["players"][me]
    lines = []
    if s["phase"] in ("buy", "auction"):
        lines.append(lot_context(s, options))
    if s["phase"] == "roll":
        refusals = [r for r in s.get("memory", {}).get("declined", []) if r["my_action"] == "offer"]
        if refusals:
            lines.append(
                "Отказы по моим заявкам, участок/цена/число отказов: "
                + ", ".join(f"{r['lot']}/{r['price']}/{r['times']}" for r in refusals)
            )
    if s["phase"] in ("buy", "roll", "auction", "reply") and not player["jail"]:
        rents = {}
        for total in range(2, 13):
            i = (player["pos"] + total) % len(BOARD)
            if s["owners"][i] not in (-1, me) and s["rent"][i]:
                rents[i] = s["rent"][i]
        lines.append(
            f"Наличные {player['cash']}. Чужая рента впереди на 2–12 клеток: {brief(rents)}. "
            "Сравни остаток после сделки с возможным платежом. Учитывай также налоги."
        )
    return "\n".join(lines)


def decide(s, options, history, settings, use_tools, remaining, report):
    variant = settings["COMPACT_POLICY"]
    style = STYLES[variant]
    focus = s.get("memory", {}).get("strategy", {})
    review = bool(focus.get("review"))
    view = position(
        s,
        options,
        variant in ("initiative", "growth"),
        variant in ("race", "campaign", "discipline", "portfolio", "receipt"),
    )
    if variant in ("portfolio", "receipt"):
        from bots.llm.portfolio import picture

        view += "\n" + picture(s, options)
        if s["phase"] in ("buy", "auction"):
            view += "\n" + lot_context(s, options)
            view += (
                "\nОтказ на аукционе окончателен. Учитывай цену, при которой ещё выгодно помешать стройке."
            )
        if s["phase"] == "roll":
            view += (
                "\nВерхняя граница цены — бюджет, не совет. Номинал заложенного участка завышает его ценность. "
                "Если продавец уже отклонил лучшую цену, что изменилось? Не трать время на бесполезные торги. "
                "Когда не видишь выгодной сделки или стройки, roll сохраняет капитал и даёт шанс купить у банка."
            )
    if variant == "receipt":
        from bots.llm.portfolio import receipts

        view += "\n" + receipts(s, options, history)
    if variant == "campaign":
        view += "\n" + station_summary(s, options)
    if variant == "discipline":
        view += "\n" + negotiation_context(s, options)
    if review:
        view += (
            "\ntarget — твоя цель, номера группы через +, capital или keep. Уточни её при смене ситуации."
        )
    view += "\nНенужные целые поля заполни нулями. Деньги выбирай в указанных границах."
    if settings.get("COMPACT_CUSTOM_STYLE") or (s.get("_style") and s["_style"] != style):
        # Пользовательский текст не должен попадать в системное сообщение.
        style = ""
        if s.get("_style"):
            view += "\nСтиль игры по выбору игрока: " + s["_style"]
    messages = [dict(role="system", content=RULES + " " + style), dict(role="user", content=view)]
    queries = {}
    if use_tools and remaining > 1:
        for tool in tools.schemas(s, options):
            f = tool["function"]
            queries[f["name"]] = f["parameters"]["required"]
    report["available_tools"] = sorted(queries)
    report["context"] = dict(phase=s["phase"], review=review)
    report["tool_results"] = []
    with openrouter.open_client(settings) as client:
        for i in range(remaining):
            report["step"] = f"запрос {report['requests'] + 1}"
            report["final_only"] = i + 1 == remaining
            ask = queries if i == 0 and remaining > 1 else {}
            request = messages.copy()
            if ask:
                spec = [name + "(" + ",".join(fields) + ")" for name, fields in ask.items()]
                request.append(
                    dict(
                        role="user",
                        content="Для проверки цены, риска, профиля или стройки можно вместо хода выбрать расчёт: "
                        + ", ".join(spec),
                    )
                )
            schema = output_schema(options, ask, review, variant not in ("network", "builder"))
            # При повторе выводим только допустимые пары (действие, объект).
            # Выбор действия и цены остаётся за моделью.
            if report.get("repair_reason") and "lot" in schema["properties"]:
                schema = repair_schema(schema, options)
                request.append(
                    dict(
                        role="user",
                        content=(
                            "В исправленном ответе укажи участок после @ в action. "
                            "Выбери одно значение из списка "
                            + brief(schema["properties"]["action"]["enum"])
                            + ". Число после @ — номер участка. Цену выбери отдельно."
                        ),
                    )
                )
            try:
                reply = openrouter.chat(client, request, settings, [], report, response_schema=schema)
                obj = json.loads(reply.get("content") or "{}")
                if not isinstance(obj, dict) or not isinstance(obj.get("action"), str):
                    raise ModelError("Нужен JSON с полем action.", category="answer")
                kind = obj["action"]
                if kind not in schema["properties"]["action"]["enum"]:
                    raise ValueError("Действие должно совпадать с доступной командой из схемы.")
                if "lot" not in schema["properties"] and "@" in kind:
                    kind, lot = kind.split("@", 1)
                    obj["lot"] = int(lot)
                if kind in ask:
                    args = {k: obj[k] for k in ask[kind]}
                    report["tool_calls"] += 1
                    result = tools.run(kind, args, s, options, history)
                    report["tool_results"].append(
                        dict(tool=kind, args=args, request=report["requests"], result=result)
                    )
                    report.setdefault("tools_used", []).append(kind)
                    messages.append(
                        dict(
                            role="user",
                            content=kind
                            + " "
                            + brief(args)
                            + " → "
                            + brief(result)
                            + "\nТеперь выбери действие.",
                        )
                    )
                    continue
                move = {"action": kind, **{k: obj[k] for k in FIELDS.get(kind, ())}}
                action = resolve(move, options)
                why = safe_text(obj.get("why"), settings["OPENROUTER_API_KEY"])[:145]
                target = obj.get("target", "keep")
                if not isinstance(target, str) or target not in TARGETS:
                    target = "keep"
                if review:
                    report["note"] = dict(target=target, thesis=why)
                report["explanation"] = dict(goal=target, why=why)
                return action
            except (ValueError, KeyError, ModelError) as err:
                if isinstance(err, ModelError) and err.category != "answer":
                    raise
                reason = (
                    str(err)
                    if isinstance(err, ValueError) and not isinstance(err, json.JSONDecodeError)
                    else "Проверь JSON, тип и обязательные поля действия."
                )
                if i + 1 >= remaining:
                    raise ModelError(reason, category="answer") from err
                report["repaired_failures"] = report.get("repaired_failures", 0) + 1
                report["repair_reason"] = reason
                messages.append(
                    dict(role="user", content=reason + " Исправь команду, выбери допустимое действие.")
                )


def repair_schema(schema, options):
    """Запрещаем лишь невозможные по правилам сочетания команды и поля."""
    props = schema["properties"]
    names = []
    for kind, limits in options.items():
        if "lot" not in FIELDS.get(kind, ()):
            names.append(kind)
            continue
        lots = (
            limits.get("lots")
            or limits.get("price_by_lot")
            or limits.get("max_price_by_lot_then_buyer")
            or limits.get("lot_to_bank_amount", {})
        )
        names.extend(f"{kind}@{i}" for i in lots)
    props.pop("lot")
    props["action"]["enum"] = names
    schema["required"] = list(props)
    return schema
