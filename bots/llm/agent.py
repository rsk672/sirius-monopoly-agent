"""Цикл агента. Модель может запросить расчёт перед выбором хода."""

import json
import os
from pathlib import Path

from bots.llm import compact, openrouter, tools
from bots.llm.diagnostics import ModelError, safe_text
from bots.llm.state import FIELDS, resolve
from bots.llm.strategy import TARGETS

ENV_FILE = Path(__file__).with_name(".env")
DEFAULTS = dict(
    OPENROUTER_API_KEY="",
    OPENROUTER_URL="https://openrouter.ai/api/v1",
    OPENROUTER_MODEL="mistralai/mistral-5-nano",
    OPENROUTER_PROVIDER="mistral/zdr",
    OPENROUTER_TIMEOUT="65",
    OPENROUTER_REASONING="true",
    OPENROUTER_REASONING_EFFORT="low",
    OPENROUTER_MAX_TOKENS="8192",
    OPENROUTER_MAX_REQUESTS="200",
    OPENROUTER_USE_TOOLS="true",
    LLM_LOG_DIR="logs/llm",
    LLM_EXPLAIN="true",
    LLM_STYLE="",
    LLM_COMPACT_POLICY="receipt",
    LLM_DECISION_RETRIES="0",
    OPENROUTER_MAX_CALLS_PER_DECISION="3",
)


def settings():
    values = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and k in DEFAULTS:
                values[k] = v.strip().strip("'\042")
    config = {k: os.getenv(k) or values.get(k) or v for k, v in DEFAULTS.items()}
    if config["OPENROUTER_MODEL"] != DEFAULTS["OPENROUTER_MODEL"]:
        # Настройки маршрута Nano не должны применяться к другим моделям.
        for key, default in (("OPENROUTER_PROVIDER", ""), ("OPENROUTER_MAX_TOKENS", ""),
                             ("OPENROUTER_REASONING", "false"), ("OPENROUTER_MAX_CALLS_PER_DECISION", "2")):
            config[key] = os.getenv(key) or values.get(key) or default
    return config


def output_schema(options, queries, review):
    """Поле action задаёт тип. Числа модель выбирает сама."""
    props = {"action": dict(type="string", enum=[*options, *queries])}
    fields = {k for a in options for k in FIELDS.get(a, ())}
    for params in queries.values():
        fields.update(params)
    for k in sorted(fields):
        props[k] = {"type": "integer"}
    if review:
        focus = {"type": "string", "enum": [*TARGETS, "keep"]}
        props = {"target": focus, **props}
    props["why"] = {"type": "string"}
    return dict(type="object", properties=props, additionalProperties=False, required=list(props))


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


def request_for_turn(messages, options, queries, review, repair):
    """При исправлении уточняем только допустимые пары действия и участка."""
    schema = output_schema(options, queries, review)
    request = messages.copy()
    if queries:
        spec = [name + "(" + ",".join(fields) + ")" for name, fields in queries.items()]
        hint = "Для проверки цены, риска, профиля или стройки можно вместо хода выбрать расчёт: " + ", ".join(spec)
        request.append(dict(role="user", content=hint))
    if repair and "lot" in schema["properties"]:
        schema = repair_schema(schema, options)
        choices = compact.brief(schema["properties"]["action"]["enum"])
        hint = ("В исправленном ответе укажи участок после @ в action. "
                f"Выбери одно значение из списка {choices}. Число после @ — номер участка. Цену выбери отдельно.")
        request.append(dict(role="user", content=hint))
    return request, schema


def parse(reply, schema):
    obj = json.loads(reply.get("content") or "{}")
    if not isinstance(obj, dict) or not isinstance(obj.get("action"), str):
        raise ModelError("Нужен JSON с полем action.", category="answer")
    kind = obj["action"]
    if kind not in schema["properties"]["action"]["enum"]:
        raise ValueError("Действие должно совпадать с доступной командой из схемы.")
    if "@" in kind:
        kind, lot = kind.split("@", 1)
        obj["lot"] = int(lot)
    return kind, obj


def decide(s, options, history, settings, use_tools, remaining, report):
    if not settings["OPENROUTER_API_KEY"]:
        raise ModelError("Не задан OPENROUTER_API_KEY.")
    review = bool(s.get("memory", {}).get("strategy", {}).get("review"))
    messages = compact.messages(s, options, history, review)
    queries = tools.available(s, options) if use_tools and remaining > 1 else {}
    report.update(available_tools=sorted(queries), tool_results=[], context=dict(phase=s["phase"], review=review))

    with openrouter.open_client(settings) as client:
        for i in range(remaining):
            report["step"] = f"запрос {report['requests'] + 1}"
            ask = queries if i == 0 else {}
            request, schema = request_for_turn(messages, options, ask, review, report.get("repair_reason"))
            try:
                reply = openrouter.chat(client, request, settings, ask, report, response_schema=schema)
                kind, obj = parse(reply, schema)
                if kind in ask:
                    args = {k: obj[k] for k in ask[kind]}
                    report["tool_calls"] += 1
                    result = tools.run(kind, args, s, options, history)
                    report["tool_results"].append(
                        dict(tool=kind, args=args, request=report["requests"], result=result)
                    )
                    answer = f"{kind} {compact.brief(args)} → {compact.brief(result)}\nТеперь выбери действие."
                    messages.append(dict(role="user", content=answer))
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
