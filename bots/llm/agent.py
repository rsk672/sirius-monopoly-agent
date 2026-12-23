"""Единый цикл решения. Транспорт не знает правил игры."""

import json
import os
import re
from pathlib import Path
from bots.llm import openrouter
from bots.llm.diagnostics import ModelError
from bots.llm.memory import clean_note
from bots.llm.prompts import focus, instructions, result_guidance, tool_guidance
from bots.llm.state import FIELDS, public_actions, public_view, resolve
from bots.llm.tools import building_hint, schemas, execute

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
    LLM_LOG_DIR="logs/llm",
    OPENROUTER_MAX_CALLS_PER_DECISION="2",
)


def settings():
    values = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and k in DEFAULTS:
                values[k] = v.strip().strip("'\042")
    return {k: os.getenv(k) or values.get(k) or v for k, v in DEFAULTS.items()}


def _decision_schema(options, notes=()):
    # В строгой схеме Groq все ключи обязательны. Неиспользуемые поля равны null.
    props = {"action": {"type": "string", "enum": sorted(options)}}
    fields = {field for k in options for field in FIELDS.get(k, ())}
    for field in sorted(fields):
        actions = sorted(k for k in options if field in FIELDS.get(k, ()))
        props[field] = {
            "anyOf": [{"type": "integer"}, {"type": "null"}],
            "description": f"Обязательно число для {', '.join(actions)}. Иначе null.",
        }
    for key in notes:
        value = {"type": "string"}
        if key == "prediction":
            value["enum"] = ["accept", "reject", "counter"]
        props[key] = {"anyOf": [value, {"type": "null"}]}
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


def _answer(content, options, schema, notes=(), report=None, secret=""):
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
    extra = {}
    if isinstance(data, dict):
        # Схема разных действий допускает null в неиспользуемых полях.
        for key in ("lot", "buyer", "price", "amount"):
            if key in data and data[key] is None:
                del data[key]
        extra = {key: data.pop(key) for key in notes if key in data}
    try:
        move = resolve(data, options)
        if report is not None and extra:
            report["note"] = clean_note(extra, secret)
        return move
    except ValueError as err:
        # resolve() emits only locally authored strings; never echo model output.
        raise ModelError(str(err), category="answer") from err


def decide(state, options, history, settings, use_tools, remaining, report):
    if not settings["OPENROUTER_API_KEY"]:
        raise ModelError("Не задан OPENROUTER_API_KEY.")
    tools = schemas(state, options) if use_tools and remaining > 1 else []
    allowed = {t["function"]["name"] for t in tools}
    report["available_tools"] = sorted(allowed)
    actions = public_actions(options, state)
    if "build" in options:
        tip = building_hint(state, options)
        report["building_hint"] = tip
        actions["build"] = {**actions["build"], "hint": tip}
    if "previous_offer_by_lot" in actions.get("offer", {}):
        report["previous_offer_by_lot"] = actions["offer"]["previous_offer_by_lot"]
    if "exceptions_lot_buyer_max" in actions.get("sell", {}):
        report["exceptions_lot_buyer_max"] = actions["sell"]["exceptions_lot_buyer_max"]
    prompt = instructions(state, options)
    mode = state.get("memory", {}).get("mode", "off")
    notes = []
    if mode in ("adaptive", "plan") and {"offer", "sell", "counter"} & options.keys():
        notes.extend(["prediction", "hypothesis"])
        prompt += ("\nПри offer, sell или counter добавь в тот же JSON prediction (accept, reject или counter) "
                   "и hypothesis (одна фраза о поведении адресата по фактам). Покупатель не может ответить counter. "
                   "При других действиях оба поля null.")
    if mode == "plan" and state["phase"] in ("roll", "reply", "auction"):
        notes.append("plan")
        prompt += ("\nВ том же JSON поле plan — цель с номером участка, следующий шаг и условие отмены до 120 символов по-русски. "
                   "Если просто бросаешь кубики или нет цели — null. "
                   "Сохрани замысел между ходами. null оставляет план, строка clear отменяет.")
    view = public_view(state)
    summary = focus(state, actions)
    payload = dict(state=view, actions=actions)
    if summary:
        payload["focus"] = summary
    base = [
        dict(role="system", content=prompt),
        dict(
            role="user",
            content=json.dumps(
                payload,
                ensure_ascii=False, separators=(",", ":")
            ),
        ),
    ]
    messages = base.copy()
    if tools:
        messages[0] = dict(role="system", content=prompt + "\n" + tool_guidance(allowed, state["phase"]))
    recovered = False
    compact_results = []
    report["tool_results"] = compact_results
    plain = False
    structured = openrouter.supports_schema(settings)
    with openrouter.open_client(settings) as client:
        for i in range(remaining):
            report["step"] = f"запрос {i + 1}"
            report["final_only"] = i + 1 == remaining
            # На последнем шаге отправляем факты без повторного описания инструментов.
            final_request = recovered or (report["final_only"] and bool(compact_results))
            active_tools = [] if final_request else tools
            schema = _decision_schema(options, notes) if structured and not active_tools and not plain else None
            sent = list(base if final_request else messages)
            if compact_results:
                # Подсказка о смысле чисел нужна и после отключения инструментов.
                explanation = result_guidance(state["phase"], compact_results)
                sent[0] = dict(role="system", content=sent[0]["content"] + "\n" + explanation)
            if final_request:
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
                        content="Верни команду с полем action в JSON без вызовов функций."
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
                    return _answer(msg.get("content"), options, schema, notes, report, settings["OPENROUTER_API_KEY"])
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
                    attempt = {"reason": "Недоступный инструмент или неверная форма вызова."}
                    try:
                        r = execute(c, allowed, state, options, history, attempt)
                    except (TypeError, KeyError, ValueError, RecursionError) as err:
                        report["rejected_tool"] = attempt
                        raise ModelError(
                            attempt["reason"], category="answer"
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
                    report.setdefault("tools_used", []).append(c["function"]["name"])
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
