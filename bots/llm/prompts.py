"""Правила, подсказки для текущей фазы и работа с памятью партии."""

from engine import BOARD
from bots.llm.state import FIELDS, STREET_PREMIUM_PERCENT, completes_street, two_lot_options, first_house_budget

SYSTEM_PROMPT = """Ты играешь в «Монополию». me — твой номер, active — чей сейчас ход.
Побеждает последний платёжеспособный игрок. В конце раунда limit побеждает лидер по капиталу
среди оставшихся. Капитал равен деньгам плюс номинал участков и стоимость построек
минус залоги с процентами. За проход старта получаешь 200. Третий дубль подряд ведёт в тюрьму.
За попадание на чужой незаложенный участок платишь владельцу ренту.
Улица (район) — все участки одного цвета. Если они принадлежат одному игроку, базовая рента удваивается.
Если на такой улице нет залогов, владелец может равномерно строить дома (до четырёх на участке), затем отели.
Залог отключает ренту. Если денег после продажи построек и залога участков не хватит на долг, ты банкрот.

reserve — рекомендуемый остаток на платежи. После траты ниже него проверь риск нехватки денег. Перед ходом выбери достижимую цель на несколько ходов и оцени, что сможешь сделать после оплаты.
В race.lead твой капитал минус капитал сильнейшего соперника. rounds_after — сколько полных раундов останется после текущего.
Пока есть время, создай источник ренты. Собери одну улицу и развивай её: от второго и третьего домов рента часто растёт особенно сильно.
В race.i_need указаны последние недостающие участки. with_house — бюджет на покупку по номиналу, снятие залогов и первый дом.
Если участок свободен, сохрани на него деньги. Если занят, оцени сделку. При нехватке денег можно продать лишний участок.
В race.rivals_need у каждого соперника указаны недостающие ему последние участки. Удерживай их или борись за них на торгах.
Сравни с вариантом ничего не тратить. Меняй цель, если её уже нельзя достичь или появилась более срочная угроза.
К финишу защищай отрыв или ищи способ отыграться до конца партии. Рента от лидера сокращает отставание на двойную сумму платежа.
В board номер участка — lot, owner=-1 означает свободный участок, level=5 — отель.
Группы с group=-1 не цветовые. Рента станций зависит от их числа, коммунальных — ещё и от кубиков.
special содержит тип клетки и сумму. Используй текущее поле и публичные события. Планы и гипотезы могут устареть.

Итоговый ход — одна JSON-команда с полем "action" и параметрами из сигнатуры, без пояснений.
Параметры целые, диапазоны включают границы. Если схема требует лишнее поле, ставь null."""

BUYER_STRATEGY = """Цена по номиналу сохраняет капитал. Главная выгода последнего участка — право строить.
Два участка из трёх ещё не дают этого права. Не срывай ради них завершение другой улицы."""

# Примеры условные. Пара ситуаций с разными решениями вместо одного образца по умолчанию.
EXAMPLES = {
    "auction": """limit(amount) задаёт потолок. Ставка растёт автоматически с шагом до 10. pass окончательно выводит из торгов.
Покупка дешевле nominal сразу увеличивает капитал на разницу. Если соперник получит улицу, даже проигранные торги могут оставить ему меньше денег на дома.
При большой скидке и малом бюджете снизь потолок до доступной безопасной суммы. Даже маленькая ставка может принести весь дисконт.
Ориентир резерва гибкий. В конце партии при отставании ищи выигрыш на скидках. Когда даже минимум невыгоден, выбирай pass.""",
    "build": """Ты уже собрал улицу. Теперь преврати её в источник ренты. До броска можно строить несколько раз.
Если после дома хватит на платежи и соперники ещё будут ходить, обычно выгоднее построить сейчас, чем покупать одиночный участок.
resale_loss_by_lot — убыток при срочной продаже улучшения. До последнего раунда при одном reserve в hint обычно отложи стройку.
build.hint учитывает запас и доходность. level_after=5 означает отель, он возвращает банку четыре дома.
expected_gain_by_lot — средняя прибавка ренты за ближайшие броски соперников без карт и повторов. Сравни и рост ренты за цену улучшения.
Если сопернику остался один ход, важнее всего шанс получить с него достаточную ренту. Если никто больше не ходит, дом уже не принесёт доход.
Для стройки верни action=build и один номер lot из build.lots. Список участков в lot недопустим.
Сравни отель с очередным домом на другой улице. Не трать весь запас на небольшой прирост.""",
    "trade": """Если можно собрать улицу сейчас, рассмотри покупку и постройку до броска.
Если до дома не хватает денег, оцени продажу одиночного участка без усиления соперника.
Без конкретной выгоды лучше roll, чем обмен денег на случайный участок по номиналу.""",
    "jail": """Когда свободных участков ещё много, часто выгодно заплатить 50 за выход из тюрьмы (bail)
или использовать карточку (release), чтобы раньше вернуться на поле и успеть купить участки.
Ближе к концу партии, когда у соперников много домов и отелей, иногда выгоднее остаться
в тюрьме, чтобы не попасть на высокую ренту. Для этого можно выбрать roll и попробовать выбросить дубль.
При дубле ты выйдешь и пойдёшь по полю. После третьей неудачи придётся заплатить 50 и сделать ход.""",
    "debt": """Примеры. Нужна небольшая сумма → mortgage одиночного участка.
Залога недостаточно → sell_building, а при нехватке домов для размена отеля возможен sell_group.""",
    "transfer": """Примеры. У тебя вся улица, осталось снять один залог и денег хватит на дома → redeem.
Нужны наличные → keep_mortgage, заплатишь только проценты.""",
}


def tool_guidance(available, phase):
    """Модель решает, есть ли вариант, который стоит проверить."""
    if phase == "auction" and "evaluate_purchase" in available:
        return ("В auto_check уже проверена одна ставка. Перед выбором другого потолка вызови "
                "evaluate_purchase(price) для этой суммы. Сравни с минимумом и pass.")
    if "compare_buildings" in available:
        tip = ("При нескольких вариантах или перед отелем сначала вызови compare_buildings({}). "
               "Сравни рост ренты, стоимость и шансы по каждому сопернику. Затем выбери ход.")
        if "evaluate_trade" in available:
            tip += " Если для плана важнее сделка, её можно проверить через evaluate_trade."
        return tip
    hints = ["Инструмент считает последствия и не делает ход. Для расчёта вызови функцию, дождись результата. "
             "Для очевидного отказа или броска сразу верни ход."]
    if "evaluate_trade" in available:
        hints.append("До offer или sell сначала вызови evaluate_trade(lot, price) с точной ценой сделки. "
                     "При нескольких покупателях добавь player. Для пары проверь обе цены одним вызовом.")
    return "\n".join(hints)


def optimized_guidance(phase, actions):
    """Короткая памятка к уже посчитанным данным в режиме экономии запросов."""
    lines = ["Все расчёты уже выполнены локально в state и actions; инструменты не нужны, верни команду одним JSON."]
    if phase == "roll":
        if "build" in actions:
            lines.append("actions.build.comparison содержит по каждому lot поля level_after, cost, rent_gain, "
                         "resale_loss, cash_after, rent_after, hits_out_of_36 и expected_gain.")
        offer = actions.get("offer", {})
        if offer.get("targets"):
            lines.append("actions.offer.targets[].evaluation — последствия покупки по suggested_bid, "
                         "evaluation_at_max — при максимальной цене с домом; funding_evaluation — продажа для покрытия нехватки.")
        if offer.get("pairs"):
            lines.append("actions.offer.pairs[].offers содержат оценку if_both_accept для обоих порядков покупок.")
        if offer.get("candidates"):
            lines.append("actions.offer.candidates — оценка покупки перспективных одиночных участков.")
        if "sell" in actions:
            lines.append("Для продажи минимум равен book_value_by_lot, а для завершения улицы покупателя — street_lot_buyer_min.")
    if phase == "auction" and actions.get("limit", {}).get("ceilings"):
        lines.append("actions.limit.ceilings содержит cash_after, риск следующего броска, completes_set, "
                     "blocks_players и capital_gain для нескольких допустимых потолков.")
    return "\n".join(lines)


def final_instructions(phase, options, notes, *, has_results=True):
    """После расчёта нужны только смысл чисел и формат допустимого ответа."""
    if phase == "buy":
        return ('Монополия. buy — купить по номиналу, auction — открыть торги для всех, включая тебя. '
                'Учти остаток cash_after, запас reserve, риск платежа из 36 бросков, сбор группы и блокировку соперника. '
                'В group_owners значение -1 означает свободный участок. Верни только JSON с полем action: buy или auction.')
    signatures = ", ".join(f"{k}({', '.join(FIELDS.get(k, ()))})" for k in options)
    lines = [
        "Используй tool_results." if has_results else "Оцени позицию.",
        f"Допустимы {signatures}.",
        'JSON с полем "action" и целыми параметрами. Лишние поля схемы — null. Без пояснений.',
        "Сохрани reserve на платежи. insufficient_out_of_36 — риск нехватки денег из 36 бросков, max_needed — пик.",
    ]
    if phase == "reply":
        lines.append("accept — сделка по trade.price, reject — отказ. Учитывай роль my_role и остаток денег. "
                     "Продавцу нельзя ниже min_sale_price. buyer_free_after_house — остаток сверх резерва после дома. Не помогай сопернику сразу застроиться.")
        if "counter" in options:
            lines.append("Для counter выбери цену из counters или свою в пределах actions.counter.price. Учитывай прошлый отказ.")
    elif phase == "auction":
        lines.append("limit задаёт потолок, pass завершает торги для тебя. Если никто не перебьёт, достаточно минимума.")
        if has_results:
            lines.append("Сравни minimum_bid и проверенную ставку.")
    else:
        if "build" in options:
            lines.append("expected_gain — прибавка ренты за ближайшие броски, level_after=5 — отель. "
                         "Сравни rent_gain за единицу cost и убыток resale_loss при продаже. Обычно не строй ниже reserve.")
        if "offer" in options or "sell" in options:
            lines.append("Расчёт не заключил сделку. offer покупает, sell продаёт. Проверь роль и цену. "
                         "buyer_free_after_house — остаток сверх резерва после дома. Для пары отправь только первое предложение. Без выгоды выбери roll.")
    if "prediction" in notes:
        if phase == "reply":
            lines.append("Для counter добавь prediction (accept/reject) и краткую hypothesis, иначе null.")
        else:
            lines.append("Для offer/sell/counter добавь prediction (accept/reject/counter) и краткую hypothesis, иначе null.")
    if "plan" in notes:
        lines.append("plan — цель до 120 символов, null сохраняет прежнюю, clear отменяет.")
    return " ".join(lines)


def result_guidance(phase, results):
    """Разбор уже запрошенных фактов. Новых расчётов и запретов здесь нет."""
    names = {r["tool"] for r in results}
    hints = []
    if "evaluate_trade" in names or "evaluate_purchase" in names:
        hints.append(
            "insufficient_out_of_36 — в скольких из 36 исходов следующего броска тебе не хватит наличных "
            "на платёж без учёта карт. Возможен вынужденный залог. Это ещё не банкротство. "
            "Даже ноль не гарантирует денег на следующие торги. Расчёт относится только к проверенной цене."
        )
        house_fields = {"cash_after_first_house", "buyer_cash_after_first_house"}
        if any(house_fields.intersection(r["result"]) for r in results if isinstance(r["result"], dict)):
            hints.append("Остаток после первого дома предполагает выкуп всех залогов улицы. "
                         "Минус показывает, сколько ещё нужно найти. Для постройки также нужен дом в банке.")
    if "evaluate_trade" in names:
        deals = [r["result"] for r in results if r["tool"] == "evaluate_trade"]
        roles = {d["my_role"] for d in deals}
        if "buyer" in roles:
            hints.append("При my_role=buyer ты платишь. Проверь остаток после дома. Если меньше reserve, "
                         "оцени угрозу потери аукционов. Без срочной выгоды отложи сделку. "
                         "Учитывай и первый шаг цепочки. Не трать деньги на чужой одиночный участок без конкретной выгоды.")
            if any("if_both_accept" in d for d in deals):
                hints.append("if_both_accept — сценарий, согласия пока нет. cash_if_refused останется при отказе второго, "
                             "cash_with_house — после обеих покупок и дома. Оцени, оправдано ли изменение отрыва lead_after.")
            if phase == "roll":
                deal = next(d for d in reversed(deals) if d["my_role"] == "buyer")
                hints.append("Проверка ничего не купила. Если выбрал эту сделку, "
                             f"верни action=offer, lot={deal['lot']}, price={deal['price']}. "
                             "При согласии продавца сможешь продолжить ход до броска. Если сделка не нужна, можно выбрать roll.")
        if "seller" in roles:
            hints.append("При my_role=seller это твой участок. Сравни цену с min_sale_price и проверь, "
                         "сможет ли покупатель строить дома после сделки.")
            if phase == "roll":
                hints.append("Для продажи своего участка выбери sell(lot, buyer, price) с тремя числами. "
                             "Если решил оставить участок и других планов нет, выбери roll. "
                             "Команда offer предназначена для покупки чужого участка и требует два числа lot и price.")
        if phase == "reply":
            hints.append("accept относится к исходному предложению. Для отказа выбери reject.")
    if "evaluate_purchase" in names:
        hints.append("Сопоставь cash_after с max_needed на ближайший бросок. Учти выгоду от полной группы "
                     "(completes_set) или блокировки соперника (blocks_players).")
        if phase == "auction":
            hints.append("Сравни три варианта. risk_before_bid — число рискованных исходов с текущими деньгами. "
                         "minimum_bid показывает покупку по минимуму, next_roll_without_cards — по проверенному потолку. "
                         "Если минимум приносит прибыль и не добавляет рискованных исходов, обычно выгодно участвовать. "
                         "При can_be_outbid=false достаточно limit с amount=minimum_bid.price. "
                         "Если соперник может собрать улицу, постарайся поднять цену в пределах своих возможностей. "
                         "Не превышай проверенный потолок.")
    return "\n".join(hints)


def seller_history(state, lot):
    """Масштаб прошлых цен на сегодняшний номинал. Только фактические ответы продавца."""
    seller = state["owners"][lot]
    card = state.get("memory", {}).get("opponents", {}).get(seller, {})
    nominal = BOARD[lot].price
    parts = [f"№{lot} номинал {nominal}, игрок {seller}"]
    for r in card.get("replies", []):
        if r["role"] != "seller" or r.get("mortgaged"):
            continue
        price = round(nominal * r["price"] / r["nominal"])
        subject = "за последний" if r["last"] else "за непоследний"
        verb = {"accept": "принял", "reject": "отклонил", "counter": "вместо"}[r["reply"]]
        text = f"{subject} {verb} {price}"
        if r.get("counter"):
            text += f' запросил {round(nominal * r["counter"] / r["nominal"])}'
        parts.append(text)
    return ", ".join(parts)


def order_evidence(state, first, last):
    """Что случилось у второго продавца в похожей ситуации. Оба порядка равноправны."""
    seller = state["owners"][last]
    card = state.get("memory", {}).get("opponents", {}).get(seller, {})
    prefix = f"Сначала №{first}, затем №{last}. Когда у игрока {seller} просили последний участок, "
    for r in card.get("replies", []):
        if r["role"] != "seller" or not r["last"] or r.get("mortgaged"):
            continue
        if r["reply"] == "reject":
            return prefix + "он отказал. Есть риск, что первая покупка напрасна."
        if r["reply"] == "counter":
            return prefix + "он назвал встречную цену. Есть шанс договориться."
        return prefix + "он продал его."
    return f"Сначала №{first}, затем №{last}. Про готовность второго продать последний нет данных."


def focus(view, actions):
    """Короткая сводка у самого решения. Никаких сведений о коде соперника."""
    me = view["players"][view["me"]]
    cash = me["cash"]
    if "build" in actions:
        return "Перед каждой стройкой проверь остаток. Если он ниже reserve, обычно лучше roll."
    if "accept" in actions and view["trade"]["from"] == view["me"]:
        t = view["trade"]
        return (f"Ты покупатель. При согласии останется {cash-t['price']}. "
                "Если встречная цена слишком высока, отклони её и отложи торг, пока условия не изменятся.")
    bids = actions.get("offer", {})
    final = bids.get("completes_my_street", [])
    if final:
        rejected = bids.get("previous_offer_by_lot", {})
        if all(rejected.get(i, 0) >= BOARD[i].price for i in final):
            facts = ", ".join(f"№{i} за {rejected[i]} при номинале {BOARD[i].price}" for i in final)
            return (f"Продавцы уже отклонили твои цены за последние участки ({facts}). "
                    "По номиналу купить уже нельзя. Если план предусматривал отказ, выполни это условие. "
                    "При отсутствии новой выгоды выбери roll и сбрось устаревший план. "
                    "Повышать цену имеет смысл, только если ожидаемая рента окупит переплату.")
        details = []
        for i in final:
            left = cash - first_house_budget(view, i, BOARD[i].price)
            details.append(f"{seller_history(view,i)}. После покупки по номиналу и дома осталось бы {left}")
        return (f"Тебе осталось купить один участок. Наличные {cash}. Прошлые цены пересчитаны на текущий номинал. "
                + ". ".join(details) + ". При остатке от reserve и времени на ренту попробуй выкуп до броска. "
                "Если остаток отрицательный, обычно выгоднее сохранить деньги на торги и выбрать roll. "
                "Если отказали в продаже последнего даже с наценкой, переключись на другую цель.")
    if bids.get("pairs"):
        facts = []
        for pair in bids["pairs"]:
            first, second = pair["lots"]
            facts.append(f"Для дома нужны №{first} и №{second}. Дом стоит {BOARD[first].build}. "
                         + seller_history(view, first) + ". " + seller_history(view, second) + ". "
                         + order_evidence(view, first, second) + " " + order_evidence(view, second, first))
        return (f"Наличные {cash}. Сопоставь два порядка покупок. Прошлые цены пересчитаны на текущий номинал. "
                + " ".join(facts) + " Выбери путь, где второй продавец готов к сделке. Проверь обе цены. "
                "Если известна успешная цена за непоследний, учитывай её. Не повторяй отклонённую цену. "
                "При риске потерять деньги без возможности достроить улицу рассмотри roll.")
    if "offer" in actions:
        return ("Пока нет доступной покупки для завершения улицы. Не финансируй чужую стройку. "
                "При отсутствии конкретного плана сохрани деньги на аукционы и бросай кубики.")
    if "limit" in actions:
        t = view["auction"]
        nominal = BOARD[t["lot"]].price
        minimum = t["bid"] + 1
        return (f"Наличные {cash}. Номинал {nominal}, минимум {minimum}. Если выйдешь сейчас, "
                f"текущий лидер торгов может получить скидку {nominal - t['bid']}. "
                "При низкой ставке и достаточном запасе выгодно конкурировать до разумного потолка.")
    return ""


def strategy_hint(state, options):
    memory = state.get("memory", {})
    tips = []
    if "opponents" in memory:
        tips.append("memory.opponents — факты по игрокам. role — кто отвечал, last=true — покупка завершала улицу. "
                    "Сравни цены как доли номинала. По одному отказу нельзя установить предел цены.")
    if "plan" in memory or "last_reply" in memory:
        tips.append("Сверь план с собственниками и последним ответом. При отказе пересмотри цену или цель. "
                    "Не продавай обратно только что собранную улицу. Реагируй на изменение денег покупателя.")
    if "offer" in options:
        tips.append("Сначала ищи покупку последнего участка по номиналу. Если продавец много раз отклонил "
                    "даже надбавку за последний участок, не спамь. Не финансируй лидера без пользы.")
    if any(completes_street(state, state["me"], i) for i in options.get("offer", {}).get("price_by_lot", {})):
        tips.append("В offer.targets suggested_bid — пример цены, max_with_house — потолок с выкупом залогов, домом и резервом. "
                    "При shortfall оцени sell.funding_sale для покрытия нехватки. Сначала дождись согласия и пересчитай бюджет.")
    if two_lot_options(state, options):
        tips.append("Проверь пару через evaluate_trade(lot, price, next_lot, next_price), если инструмент доступен. Если мало наблюдений, "
                    "предложи цену, за которую действительно купишь. Ответ должен влиять на продолжение. "
                    "Не переплачивай за первый, если оба блокируют последнюю продажу. Отправляй только один offer.")
    return " ".join(tips)


def style_note(style):
    """Пользовательская стратегия из config.style, если она задана."""
    style = style.strip() if isinstance(style, str) else ""
    return f"\nСтиль и стратегия игры: {style}" if style else ""


def instructions(state, options, notes=(), style=""):
    phase = state["phase"]
    extra = style_note(style)
    if phase == "buy":
        return final_instructions(phase, options, notes, has_results=False) + extra
    if phase == "reply":
        role = "Ты покупаешь" if state["trade"]["from"] == state["me"] else "Ты продаёшь"
        return f"Ты играешь в Монополию. {role}. " + final_instructions(phase, options, notes, has_results=False) + extra
    elif phase == "auction" and "limit" in options:
        low, high = options["limit"]["amount"]
        hint = EXAMPLES["auction"] + f"\nДопустимые ставки сейчас от {low} до {high} включительно."
        if all(out or i == state["me"] for i, out in enumerate(state["auction"]["dropped"])):
            hint += f" Все соперники вышли из торгов. Можно купить участок за {low}, указав ровно этот потолок."
    elif phase == "roll" and "build" in options:
        hint = EXAMPLES["build"]
        if "sell" in options or "offer" in options:
            hint += ("\nСохраняй полную улицу. offer — купить чужой участок, sell — продать свой. "
                     "Учитывай бюджет покупателя и ограничения цен в actions.")
            if any(low > 1 for low, _ in options.get("offer", {}).get("price_by_lot", {}).values()):
                hint += " Для повторного offer цена должна быть выше previous_offer_by_lot."
        if "redeem" in options:
            hint += " redeem выкупает залог."
        if state["players"][state["me"]]["jail"]:
            hint += "\n" + EXAMPLES["jail"]
    elif phase == "roll":
        hint = ("До броска можно строить и торговаться несколько раз. После каждого действия поле "
                "обновится. roll завершает подготовку и бросает кубики. ")
        if "offer" in options:
            hint += "offer предлагает выкупить чужой участок из actions.offer. buyer нужен только для sell. "
        if "sell" in options:
            hint += ("sell предлагает свой участок покупателю buyer в пределах его наличных. В exceptions_lot_buyer_max "
                     "указаны участок, покупатель и максимальная цена для него. Ноль запрещает продажу. ")
        if "offer" in options or "sell" in options:
            hint += ("Ориентир цены — nominal_by_lot. Цена от 1 до наличных покупателя с указанными "
                     "ограничениями. Переплата уменьшает капитал покупателя и увеличивает капитал продавца. "
                     "После отказа не повторяй сделку с изменением на единицу. ")
        if "offer" in options:
            hint += ("completes_my_street в offer — доступные для сделки последние участки. " + BUYER_STRATEGY + " ")
            if any(low > 1 for low, _ in options["offer"]["price_by_lot"].values()):
                hint += ("В previous_offer_by_lot указаны твои недавние отклонённые цены. "
                         "Предлагать столько же или меньше нельзя. "
                         "Повышать цену стоит лишь ради конкретной выгоды, например полной улицы. "
                         "Если выгоды нет, можно бросить кубики (roll). ")
        if "redeem" in options:
            hint += "redeem выкупает залог. "
        if state["players"][state["me"]]["jail"]:
            hint += EXAMPLES["jail"]
        elif "offer" in options:
            hint += EXAMPLES["trade"]
        if "sell" in options:
            hint += (" При продаже минимум — номинал за вычетом залога и процентов. "
                     f"Если покупатель соберёт улицу, нужна доплата {STREET_PREMIUM_PERCENT}% номинала. "
                     "В street_lot_buyer_min указаны участок, покупатель и итоговый минимум. "
                     "Если минимум выше бюджета покупателя, не продавай ему.")
    else:
        hint = EXAMPLES[phase]
    signatures = [f"{k}({', '.join(FIELDS.get(k, ()))})" for k in sorted(options)]
    if "sell" in options:
        hint += " После отказа не снижай цену по единице. Сделай существенную уступку в пределах минимума или прекрати торг."
    return SYSTEM_PROMPT + "\n" + hint + "\n" + strategy_hint(state, options) + extra + "\nСейчас доступны только " + ", ".join(signatures)
