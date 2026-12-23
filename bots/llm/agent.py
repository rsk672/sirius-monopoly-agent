"""Единый цикл решения. Транспорт не знает правил игры."""

import json
import os
import re
from pathlib import Path
from bots.llm import openrouter
from bots.llm.diagnostics import ModelError
from bots.llm.state import resolve
from bots.llm.tools import schemas, execute

ENV_FILE = Path(__file__).with_name(".env")
DEFAULTS = dict(
    OPENROUTER_API_KEY="",
    OPENROUTER_URL="https://openrouter.ai/api/v1",
    OPENROUTER_MODEL="openrouter/free",
    OPENROUTER_PROVIDER="",
    OPENROUTER_TIMEOUT="8",
    OPENROUTER_REASONING="false",
    OPENROUTER_MAX_TOKENS="",
    OPENROUTER_MAX_REQUESTS="200",
    OPENROUTER_USE_TOOLS="false",
    OPENROUTER_MAX_CALLS_PER_DECISION="2",
)

SYSTEM_PROMPT = """Ты управляешь одним игроком экономической настольной игры. Цель — победить.
Правила: последний оставшийся игрок побеждает; по лимиту раундов сравнивается капитал оставшихся
(наличные плюс номинал недвижимости и стоимость построек за вычетом залогов с процентами).
Игроки бросают два кубика, переходят по полю; за переход через старт начисляется 200.
Дубль даёт дополнительный бросок, третий подряд отправляет в тюрьму. В тюрьме возможны
бросок на дубль, платный выход или карточка освобождения. Свободный участок можно приобрести
по номиналу или выставить на аукцион. Лимит ставки — максимальная разрешённая тобой сумма,
не немедленная цена. Можно выйти из торгов. За чужую незаложенную собственность платят аренду.
Полный цветовой район удваивает базовую ренту. В незаложенном полном районе можно равномерно
строить дома, затем отели с учётом запасов банка. Рента станций и коммунальных предприятий
зависит от числа объектов у владельца, у коммунальных также от кубиков. Игроки могут предлагать
покупку или продажу за целую цену, принять, отклонить или, когда разрешено, ответить встречной ценой.
Залог приносит деньги и отключает ренту; выкуп стоит залог плюс процент. При долге возможны
залог и продажа построек. Непогашенный после исчерпания средств долг ведёт к банкротству.
Принимай решения самостоятельно. Получишь публичное состояние и меню действий. Вариант roll
продолжает ход без необязательной сделки или стройки. По необходимости вызови предложенные инструменты.
Ответь одним JSON-объектом: целый id выбранного варианта и только обязательные для него параметры.
Поля price и amount с диапазоном требуют целого числа внутри него, остальные поля не копируй.
Пример формата: {"id":0}. Финальный JSON — текст ответа, а не вызов функции «json».
Не возвращай пояснений. Если отдельная схема требует поле, отсутствующее у варианта, передай null."""


def settings():
    values = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and k in DEFAULTS:
                values[k] = v.strip().strip("'\042")
    return {k: os.getenv(k) or values.get(k) or v for k, v in DEFAULTS.items()}


def _decision_schema(options):
    # All fields required by Groq strict mode; optional game parameters can only be null or integer.
    props = {"id": {"type": "integer", "enum": [o["id"] for o in options]}}
    for field in ("price", "amount"):
        if any(field in o for o in options):
            props[field] = {"anyOf": [{"type": "integer"}, {"type": "null"}]}
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def _unique_pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ModelError("В JSON повторяется ключ.", category="answer")
        result[k] = v
    return result


def _answer(content, options, schema):
    if not isinstance(content, str):
        raise ModelError("Нет текстового JSON-ответа.", category="answer")
    text = content.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.I | re.S)
    if fence:
        text = fence[1]
    try:
        data = json.loads(text, object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError) as err:
        raise ModelError("Ответ не является одним JSON-объектом.", category="answer") from err
    if isinstance(data, dict) and schema is not None:
        # Never invent a price/limit. resolve() still requires it for the selected action.
        for key in ("price", "amount"):
            if key in schema["properties"] and key in data and data[key] is None:
                del data[key]
    try:
        return resolve(data, options)
    except ValueError as err:
        # resolve() emits only locally authored strings; never echo model output.
        raise ModelError(str(err), category="answer") from err


def decide(state, options, history, settings, use_tools, remaining, report):
    if not settings["OPENROUTER_API_KEY"]:
        raise ModelError("Не задан OPENROUTER_API_KEY.")
    tools = schemas(state, options) if use_tools and remaining > 1 else []
    allowed = {t["function"]["name"] for t in tools}
    messages = [
        dict(role="system", content=SYSTEM_PROMPT),
        dict(
            role="user",
            content=json.dumps(
                dict(state=state, actions=options), ensure_ascii=False, separators=(",", ":")
            ),
        ),
    ]
    base = messages[:]
    recovered = False
    compact_results = []
    plain = False
    groq = openrouter.groq_structured(settings)
    with openrouter.open_client(settings) as client:
        for i in range(remaining):
            report["step"] = f"запрос {i + 1}"
            report["final_only"] = i + 1 == remaining
            # Groq cannot combine tool use and strict structured output. For the final
            # decision pass only results actually requested by this agent as public data.
            final_request = recovered or (groq and report["final_only"])
            active_tools = [] if final_request else tools
            schema = _decision_schema(options) if groq and not active_tools and not plain else None
            sent = messages
            if final_request:
                sent = list(base)
                if compact_results:
                    sent.append(
                        dict(
                            role="user",
                            content=json.dumps(
                                {"tool_results": compact_results},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                        )
                    )
                sent.append(
                    dict(
                        role="user",
                        content="Выбери действие из исходного меню. Верни JSON текстом без вызовов функций."
                        + (
                            " Предыдущий ответ не принят: " + report["repair_reason"]
                            if recovered
                            else ""
                        ),
                    )
                )
            try:
                msg = openrouter.chat(
                    client,
                    sent,
                    settings,
                    active_tools,
                    report,
                    response_schema=schema,
                    plain=plain,
                )
                calls = msg.get("tool_calls")
                if not calls:
                    return _answer(msg.get("content"), options, schema)
                if (
                    not active_tools
                    or report["final_only"]
                    or not isinstance(calls, list)
                    or len(calls) > len(tools)
                ):
                    raise ModelError(
                        "Недопустимый вызов инструментов или исчерпан лимит решения.",
                        category="answer",
                    )
                messages.append(msg)
                seen = set()
                for c in calls:
                    try:
                        r = execute(c, allowed, state, options, history)
                    except (TypeError, KeyError, ValueError, RecursionError) as err:
                        raise ModelError(
                            "Недопустимое имя или параметры вызова инструмента.", category="answer"
                        ) from err
                    if r["tool_call_id"] in seen:
                        raise ModelError(
                            "Повтор идентификатора вызова инструмента.", category="answer"
                        )
                    seen.add(r["tool_call_id"])
                    messages.append(r)
                    compact_results.append(
                        {
                            "tool": c["function"]["name"],
                            "args": json.loads(c["function"]["arguments"]),
                            "result": json.loads(r["content"]),
                        }
                    )
                    report["tool_calls"] += 1
            except ModelError as err:
                repairable = (
                    err.category == "answer"
                    or (active_tools and err.category == "tool_protocol")
                    or (not active_tools and err.category == "output_protocol")
                    or isinstance(err, openrouter.EmptyCompletion)
                )
                if recovered or i + 1 >= remaining or not repairable:
                    raise
                recovered = True
                report["repaired_failures"] = 1
                report["repair_reason"] = str(err)
                # If an advertised schema was rejected, retry once in plain text, not with the same schema.
                plain = err.category == "output_protocol"
                continue
    raise ModelError("Агент не выбрал действие.")
