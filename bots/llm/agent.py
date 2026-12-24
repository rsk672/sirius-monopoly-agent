"""Единый цикл решения. Транспорт не знает правил игры."""

import json
import os
import re
from pathlib import Path
from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm import openrouter
from bots.llm.diagnostics import ModelError
from bots.llm.memory import clean_note
from bots.llm.prompts import (final_instructions, focus, instructions, optimized_guidance,
                              result_guidance, style_note, tool_guidance)
from bots.llm.state import FIELDS, completes_street, public_actions, public_view, resolve
from bots.llm.tools import (building_hint, cash_reserve, evaluate_purchase, evaluate_trade,
                            execute, funding_sale, preview, previous_offer, purchase_view,
                            schemas, street_targets, trade_brief)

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


def _reply_view(view, previous):
    """Только обсуждаемый участок, экономика сделки и память о её второй стороне."""
    state = {k: v for k, v in view.items()
             if k not in ("board", "columns", "special", "dice", "doubles", "trades_left")}
    trade = state["trade"]
    other = trade["seller"] if trade["my_role"] == "buyer" else trade["buyer"]
    tile = next(row for row in view["board"] if row[0] == trade["lot"])
    lot = dict(zip(view["columns"], tile))
    state["asset"] = {k: lot[k] for k in ("kind", "group", "rent", "build_cost", "mortgaged")}
    if lot["mortgaged"]:
        state["asset"].update(mortgage=lot["mortgage"], interest=lot["interest"])
    state["players"] = [p for p in view["players"] if p["id"] in (other, view["me"])]
    if previous:
        state["negotiation"] = previous
        plan = view.get("memory", {}).get("plan")
        state.pop("memory", None)
        if plan:
            state["memory"] = {"plan": plan}
    elif "memory" in view:
        memory = dict(view["memory"])
        cards = memory.pop("opponents", {})
        if other in cards:
            memory["opponents"] = {other: cards[other]}
        if memory.get("last_reply", {}).get("actor", other) != other:
            memory.pop("last_reply")
        state["memory"] = memory
    return state


def _enrich_actions_for_direct(state, options, history, actions, reserve):
    """Переносит расчёты инструментов в actions, чтобы решение уложилось в один запрос."""
    me = state["me"]
    if "offer" in actions:
        offer = actions["offer"]
        lot_prices = options.get("offer", {}).get("price_by_lot", {})
        evaluated = set()
        for target in offer.get("targets", []):
            lot = target["lot"]
            low, high = lot_prices[lot]
            price = target.get("suggested_bid")
            if price is None:
                price = max(low, min(high, BOARD[lot].price))
            target["evaluation"] = trade_brief(
                evaluate_trade(state, options, history, price, lot=lot)
            )
            evaluated.add(lot)
            cap = target.get("max_with_house")
            if type(cap) is int and price < cap <= high:
                target["evaluation_at_max"] = trade_brief(
                    evaluate_trade(state, options, history, cap, lot=lot)
                )
        rivals_need = set()
        for other in state["players"]:
            if other["out"] or other["id"] == me:
                continue
            for lots in GROUPS.values():
                missing = [i for i in lots if state["owners"][i] != other["id"]]
                if len(missing) == 1:
                    rivals_need.add(missing[0])
        candidates = []
        pair_lots = {i for pair in offer.get("pairs", []) for i in pair["lots"]}
        for lot, (low, high) in lot_prices.items():
            if lot in evaluated or lot in pair_lots:
                continue
            group = _group_lots(lot)
            partial = any(state["owners"][j] == me for j in group if j != lot)
            if not partial and lot not in rivals_need:
                continue
            price = max(low, min(high, BOARD[lot].price))
            candidates.append(dict(
                lot=lot, price=price,
                evaluation=trade_brief(evaluate_trade(state, options, history, price, lot=lot),
                                       compact=True),
            ))
        if candidates:
            offer["candidates"] = candidates
        for pair in offer.get("pairs", []):
            first, second = pair["lots"]
            entries = []
            for lot, other in ((first, second), (second, first)):
                low, high = lot_prices[lot]
                price = max(low, min(high, BOARD[lot].price))
                low2, high2 = lot_prices[other]
                next_price = max(low2, min(high2, BOARD[other].price))
                facts = evaluate_trade(state, options, history, price, lot=lot,
                                       next_lot=other, next_price=next_price)
                entries.append(dict(lot=lot, price=price, next_lot=other,
                                    next_price=next_price, evaluation=trade_brief(facts)))
            pair["offers"] = entries
    if "sell" in actions:
        sell_lots = options.get("sell", {}).get("max_price_by_lot_then_buyer", {})
        actions["sell"]["book_value_by_lot"] = {
            lot: BOARD[lot].price - (
                BOARD[lot].mortgage + BOARD[lot].interest if state["mortgaged"][lot] else 0
            )
            for lot in sell_lots
        }
        sale = actions["sell"].get("funding_sale")
        if sale:
            facts = evaluate_trade(state, options, history, sale["price"],
                                   lot=sale["lot"], player=sale["buyer"])
            actions["sell"]["funding_evaluation"] = trade_brief(facts)
    if "limit" in options:
        low, high = options["limit"]["amount"]
        nominal = BOARD[state["auction"]["lot"]].price
        cash = state["players"][me]["cash"]
        prices = {
            low, high, min(high, max(low, nominal)),
            min(high, max(low, nominal * 3 // 2)),
            min(high, max(low, nominal * 2)),
            min(high, max(low, cash - reserve)),
        }
        ceilings = []
        for price in sorted(prices):
            if not low <= price <= high:
                continue
            facts = evaluate_purchase(state, options, price)
            entry = dict(
                price=price, cash_after=facts["cash_after"], capital_gain=nominal - price,
                completes_set=facts["completes_set"], blocks_players=facts["blocks_players"],
                next_roll_without_cards=facts["next_roll_without_cards"],
            )
            if "cash_after_first_house" in facts:
                entry["cash_after_first_house"] = facts["cash_after_first_house"]
            ceilings.append(entry)
        actions["limit"]["ceilings"] = ceilings


def _compact_view(view):
    lots = [dict(zip(view["columns"], row)) for row in view["board"]]
    state = {k: v for k, v in view.items() if k not in ("board", "columns", "special")}
    state["owner_by_lot"] = {t["lot"]: t["owner"] for t in lots if t["owner"] >= 0}
    levels = {t["lot"]: t["level"] for t in lots if t["level"]}
    if levels:
        state["levels_by_lot"] = levels
    state["mortgaged_lots"] = [t["lot"] for t in lots if t["mortgaged"]]
    return state


def _final_messages(view, actions, results, notes, style=""):
    """Короткий запрос после расчёта или ошибки. Полный журнал остаётся у агента."""
    phase = view["phase"]
    state = {k: v for k, v in view.items() if k not in ("board", "columns", "special")}
    if results:
        state.pop("auto_check", None)
    elif phase == "reply":
        # Для повтора сохраняем цель и последний ответ, без истории и новых прогнозов.
        memory = {k: v for k, v in state.pop("memory", {}).items() if k in ("plan", "last_reply")}
        if memory:
            state["memory"] = memory
    if not results and phase == "auction":
        state["nominal"] = state["auction"]["nominal"]
    if phase == "roll" and "board" in view:
        # Для альтернативных сделок важны владельцы и залоги, таблица всех рент уже не нужна.
        lots = [dict(zip(view["columns"], row)) for row in view["board"]]
        state["owner_by_lot"] = {t["lot"]: t["owner"] for t in lots if t["owner"] >= 0}
        state["mortgaged_lots"] = [t["lot"] for t in lots if t["mortgaged"]]
    payload = dict(state=state, actions=actions)
    if results:
        payload["tool_results"] = results
    return [
        dict(role="system", content=final_instructions(phase, actions, notes, has_results=bool(results))
             + style_note(style)),
        dict(role="user", content=json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
    ]


def _group_lots(lot):
    if lot in STATIONS:
        return STATIONS
    if lot in UTILITIES:
        return UTILITIES
    return GROUPS[BOARD[lot].group]


def decide(state, options, history, settings, use_tools, remaining, report, last_comparison=None,
           style="", optimize_requests=False):
    if not settings["OPENROUTER_API_KEY"]:
        raise ModelError("Не задан OPENROUTER_API_KEY.")
    # При ответе варианты цен уже посчитаны локально. Второй запрос нужен лишь для исправления.
    reply = state["phase"] == "reply"
    previous = previous_offer(state, history) if reply else None
    direct = reply or state["phase"] == "buy"
    optimize = use_tools and optimize_requests
    tools = (
        schemas(state, options)
        if use_tools and remaining > 1 and not direct and not optimize_requests
        else []
    )
    actions = public_actions(options, state)
    reserve = cash_reserve(state)
    report["reserve"] = reserve
    name, facts = preview(state, options, history, reserve, previous) if use_tools else (None, None)
    if name == "compare_buildings":
        # Сводка в первом запросе, полное сравнение по выбору модели.
        gains = {c["lot"]: c["expected_gain"] for c in facts}
        report["auto_check"] = {name: gains}
        if optimize:
            actions["build"] = dict(actions["build"], comparison=facts)
        else:
            actions["build"] = dict(actions["build"], expected_gain_by_lot=gains)
    elif name:
        report["auto_check"] = {name: facts}
    if "build" in options:
        tip = building_hint(state, options, facts)
        report["building_hint"] = tip
        actions["build"] = {**actions["build"], "hint": tip}
        if facts:
            if optimize:
                actions["build"]["comparison"] = facts
            else:
                actions["build"]["resale_loss_by_lot"] = {c["lot"]: c["resale_loss"] for c in facts}
                repeated = (reserve, facts) == last_comparison
                if repeated or ("lot" not in tip and state["round"] < state["limit"]):
                    tools = [t for t in tools if t["function"]["name"] != "compare_buildings"]
                    report["comparison_skipped"] = "unchanged" if repeated else "reserve"
                    if repeated:
                        actions["build"]["comparison"] = facts
    allowed = {t["function"]["name"] for t in tools}
    report["available_tools"] = sorted(allowed)
    if "offer" in actions and actions["offer"].get("completes_my_street"):
        targets = street_targets(state, options)
        if targets:
            actions["offer"]["targets"] = report["street_targets"] = targets
            if "shortfall" in targets[0]:
                sale = funding_sale(state, options, targets[0])
                if sale:
                    actions["sell"]["funding_sale"] = report["funding_sale"] = sale
    if optimize:
        _enrich_actions_for_direct(state, options, history, actions, reserve)
    if "previous_offer_by_lot" in actions.get("offer", {}):
        report["previous_offer_by_lot"] = actions["offer"]["previous_offer_by_lot"]
    if "exceptions_lot_buyer_max" in actions.get("sell", {}):
        report["exceptions_lot_buyer_max"] = actions["sell"]["exceptions_lot_buyer_max"]
    mode = state.get("memory", {}).get("mode", "off")
    notes = []
    if mode in ("adaptive", "plan") and {"offer", "sell", "counter"} & options.keys():
        notes.extend(["prediction", "hypothesis"])
    if mode == "plan" and state["phase"] in ("roll", "reply", "auction"):
        notes.append("plan")
    if previous:
        notes = []
    prompt = instructions(state, options, notes, style=style)
    if "prediction" in notes and state["phase"] != "reply":
        prompt += ("\nПри offer, sell или counter добавь в тот же JSON prediction (accept, reject или counter) "
                   "и hypothesis (одна фраза о поведении адресата по фактам). Покупатель не может ответить counter. "
                   "При других действиях оба поля null.")
    if "plan" in notes and state["phase"] != "reply":
        prompt += ("\nВ том же JSON поле plan — цель с номером участка, следующий шаг и условие отмены до 120 символов по-русски. "
                   "Если просто бросаешь кубики или нет цели — null. "
                   "Сохрани замысел между ходами. null оставляет план, строка clear отменяет.")
    if optimize:
        prompt += "\n" + optimized_guidance(state["phase"], actions)
    view = purchase_view(state) if state["phase"] == "buy" else public_view(state)
    view["reserve"] = reserve
    if optimize and state["phase"] in ("roll", "auction"):
        view = _compact_view(view)
    if name and name != "compare_buildings":
        view["auto_check"] = report["auto_check"]
    if state["phase"] == "reply":
        view = _reply_view(view, previous)
    summary = None if direct else focus(state, actions)
    payload = dict(state=view, actions=actions)
    if summary:
        payload["focus"] = summary
    messages = [
        dict(role="system", content=prompt),
        dict(
            role="user",
            content=json.dumps(
                payload,
                ensure_ascii=False, separators=(",", ":")
            ),
        ),
    ]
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
            # Позиция внутри решения не меняется. Повторный расчёт строек даст те же числа.
            report["final_only"] = i + 1 == remaining or "last_comparison" in report
            # На последнем шаге отправляем факты без повторного описания инструментов.
            final_request = recovered or (report["final_only"] and bool(compact_results))
            active_tools = [] if final_request else tools
            response_notes = () if recovered or compact_results else notes
            schema = _decision_schema(options, response_notes) if structured and not active_tools and not plain else None
            if final_request:
                sent = _final_messages(view, actions, compact_results, response_notes, style=style)
            else:
                sent = list(messages)
                if compact_results:
                    explanation = result_guidance(state["phase"], compact_results)
                    sent[0] = dict(role="system", content=sent[0]["content"] + "\n" + explanation)
            if final_request:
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
                    return _answer(msg.get("content"), options, schema, response_notes, report, settings["OPENROUTER_API_KEY"])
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
                    if c["function"]["name"] == "compare_buildings":
                        report["last_comparison"] = (reserve, facts)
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
