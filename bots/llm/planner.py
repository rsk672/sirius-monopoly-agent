"""Модель отдельно оценивает цель до запроса конкретного действия."""
import json

from engine import BOARD, STATIONS, UTILITIES
from bots.llm import openrouter
from bots.llm.economy import market_view
from bots.llm.memory import clean_note
from bots.llm.state import public_actions
from bots.llm.strategy import TARGETS


BRIEF = """Ты выбираешь план победы в Монополии перед броском. Побеждает последний оставшийся или лидер по капиталу в конце игры.
Цель — запустить собственный источник ренты раньше конкурентов. Действуй по style. Сверь старую гипотезу с результатом.
Тебе нужен достижимый следующий шаг. Банк не продаёт активы до попадания. Выкуп у игрока возможен только из buy_from_players. Права на доход переходят после согласия, заявки ничего не дают.
Сеть станций платит 25/50/100/200 за каждое попадание при 1/2/3/4 станциях без затрат на дома. Улице нужны все участки, снятие залогов и бюджет на дома. Посмотри, где уже можно строить.
Станции и предприятия застроить нельзя. Если доступна стройка, сравни рост ренты от следующего дома с покупкой другого участка. Не отдай противнику последнюю клетку для его стройки без сопоставимой собственной выгоды.
Продавец может принципиально не отдавать последнюю для тебя клетку. Сравни его сделки last_plot и other_plot. Покупай труднодоступные активы заблаговременно. Если за большую премию тебе отказывали без контрпредложения, обдумай другой проект. При отказе от номинала сравни соразмерную доходу премию и альтернативу. Простой пропуск без новых возможностей оставляет доход сопернику.
Покупка по номиналу сохраняет капитал, за премию ты теряешь капитал, а продавец выигрывает. Цену выбирай по реальным ответам и будущему доходу. Оставь деньги на развитие и долги. Чужая застройка может обанкротить тебя.
Если previous_active=true, прежняя группа уже целиком работает на тебя. Что построить или приобрести на этот доход? Копить при отставании рискованно. Ищи второй источник ренты. Можно строить до броска и продолжать ход. Для сделок у тебя есть текущий список продавцов. Отделяй пределы допустимых цен от реальной готовности продавца. Используй историю отказов, чтобы оценить шансы следующей попытки.
Верни только JSON. target — ключ одной группы или capital для финансового восстановления и сохранения отрыва. thesis — источник преимущества. next_step — один выполнимый ход сейчас с номером клетки и суммой, если нужна. alternative — другой путь при неудаче. Не меняй успешный курс без причины. Каждое описание на русском, до 110 символов. План ничего не исполняет."""


def brief(state, options):
    memory = state["memory"]
    old = memory["strategy"]
    me = state["me"]
    groups = {}
    for key, lots in TARGETS.items():
        if not lots:
            continue
        kind = "stations" if lots == STATIONS else "utilities" if lots == UTILITIES else "street"
        groups[key] = dict(kind=kind, mine=[i for i in lots if state["owners"][i] == me],
                           bank=[i for i in lots if state["owners"][i] < 0],
                           rivals={i: state["owners"][i] for i in lots if state["owners"][i] not in (-1, me)})
    actions = public_actions(options, state)
    market = market_view(state, actions)
    for lot, item in market.items():
        item["nominal"] = BOARD[lot].price
        low, high = options["offer"]["price_by_lot"][lot]
        if low > 1:
            item["previous_bid_this_turn"] = low - 1
        if high < state["players"][me]["cash"]:
            item["max_legal_price"] = high
    builds = {i: dict(cost=BOARD[i].build, rent=state["rent"][i],
                      next_rent=BOARD[i].rents[state["levels"][i] + 1])
              for i in options.get("build", {}).get("lots", [])}
    return dict(me=state["me"], round=state["round"], final_round=state["limit"],
                style=state.get("_style", ""), players=state["players"],
                groups=groups, buy_from_players=market, build_now=builds,
                pledged=[i for i, v in enumerate(state["mortgaged"]) if v],
                available={k: v for k, v in actions.items() if k != "offer"},
                sellers=memory.get("opponents", {}), declined=memory.get("declined", []),
                previous=old.get("target"), previous_since=old.get("since"),
                previous_active=old.get("all_active", False), last_responses=old.get("last_responses", []),
                previous_thesis=old.get("thesis"), alternative=old.get("alternative"),
                my_portfolio=old["now"], recent=memory.get("recent", []))


def propose(state, options, settings, report):
    schema = {"type": "object", "additionalProperties": False, "properties": {
        "target": {"type": "string", "enum": list(TARGETS)},
        "thesis": {"type": "string"}, "next_step": {"type": "string"},
        "alternative": {"type": "string"}},
        "required": ["target", "thesis", "next_step", "alternative"]}
    messages = [
        {"role": "system", "content": BRIEF},
        {"role": "user", "content": json.dumps(brief(state, options), ensure_ascii=False, separators=(",", ":"))},
    ]
    report["step"] = "пересмотр плана"
    with openrouter.open_client(settings) as client:
        reply = openrouter.chat(client, messages, settings, [], report, response_schema=schema)
    try:
        data = json.loads(reply.get("content") or "")
        if not isinstance(data, dict):
            return None
        note = clean_note({"target": data.get("target"), "thesis": data.get("thesis")},
                          settings["OPENROUTER_API_KEY"])
        if "thesis" not in note:
            return None
        for key in ("next_step", "alternative"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                return None
            if settings["OPENROUTER_API_KEY"] in value or "sk-" in value.lower():
                return None
            note[key] = value.strip()[:160]
        return note
    except (ValueError, TypeError, RecursionError):
        return None
