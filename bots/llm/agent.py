"""Единый цикл решения. Транспорт не знает правил игры."""

import json
import os
import re
from time import sleep
from pathlib import Path
from bots.llm import openrouter
from bots.llm.diagnostics import ModelError, safe_text
from bots.llm.memory import ADAPTIVE_MODES, PLAN_FIELDS, clean_note
from bots.llm.strategy import TARGETS
from bots.llm.market import resale_signals
from bots.llm.prompts import (
    final_check, focus, instructions, investment_question, question, sale_question, seller_prompt,
    result_guidance, strategy_hint, tool_guidance, negotiation_review,
)
from bots.llm.state import FIELDS, public_actions, public_view, resolve
from bots.llm.tools import schemas, execute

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
    LLM_COMPACT_POLICY="",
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


def _object(props):
    return dict(type="object", properties=props, required=list(props), additionalProperties=False)


def _decision_schema(options, notes=(), *, flat=False, can_keep=False):
    # У каждого типа хода свои поля. В offer нельзя по ошибке заполнить buyer от sell.
    moves = []
    for action, limits in options.items():
        fields = {"action": {"type": "string", "enum": [action]}}
        for field in FIELDS.get(action, ()):
            fields[field] = {"type": "integer"}
        if "lot" in fields:
            lots = (limits.get("lots") or limits.get("price_by_lot")
                    or limits.get("max_price_by_lot_then_buyer") or limits.get("lot_to_bank_amount"))
            if lots:
                fields["lot"]["enum"] = sorted(lots)
        moves.append(_object(fields))
    if flat:
        # У Gemma во вложенном move встречались объекты без action.
        props = {"action": {"type": "string", "enum": sorted(options)}}
        for field in sorted({f for kind in options for f in FIELDS.get(kind, ())}):
            spec = {"type": "integer"}
            if field == "lot":
                lots = {n for move in moves for n in move["properties"].get("lot", {}).get("enum", [])}
                if lots:
                    spec["enum"] = sorted(lots)
            if all(field in move["properties"] for move in moves):
                props[field] = spec
            else:
                props[field] = {"anyOf": [spec, {"type": "null"}]}
    elif any(k in FIELDS for k in options):
        props = {"move": {"anyOf": moves}}
    else:
        props = {"action": {"type": "string", "enum": sorted(options)}}
    for key in notes:
        value = {"type": "string"}
        if key == "target":
            props[key] = dict(type="string", enum=list(TARGETS) + (["keep"] if can_keep else []))
            continue
        if key == "thesis" and not can_keep:
            props[key] = value
            continue
        if key in ("goal", "why"):
            props[key] = value
            continue
        if key == "prediction":
            value["enum"] = ["accept", "reject", "counter"]
        if key == "plan":
            fields = {k: {"type": "string"} for k in PLAN_FIELDS}
            fields["target_lots"] = {"type": "array", "items": {"type": "integer"}}
            props[key] = {"anyOf": [_object(fields), {"type": "string", "enum": ["clear"]},
                                    {"type": "null"}]}
            continue
        props[key] = {"anyOf": [value, {"type": "null"}]}
    # Сначала цель и обоснование, затем ход и заметки для будущих ходов.
    props = {k: props[k] for k in ("target", "thesis", "goal", "why") if k in props} | props
    return _object(props)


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
        extra = {key: data.pop(key) for key in notes if key in data}
        if (schema and "move" in schema["properties"] and set(data) == {"move"}
                and isinstance(data["move"], dict)):
            data = data["move"]
        # Схема разных действий допускает null в неиспользуемых полях.
        for key in ("lot", "buyer", "price", "amount"):
            if key in data and data[key] is None:
                del data[key]
    try:
        move = resolve(data, options)
        if report is not None and "goal" in notes:
            # Пояснение к решению не должно превратиться в инструкцию следующему ходу.
            report["explanation"] = {key: safe_text(extra.pop(key, ""), secret).strip()[:240]
                                     for key in ("goal", "why")}
        if report is not None and extra:
            report["note"] = clean_note(extra, secret)
        return move
    except ValueError as err:
        # resolve() emits only locally authored strings; never echo model output.
        raise ModelError(str(err), category="answer") from err


def _pack_results(rows):
    """Общие поля нескольких расчётов передаём один раз. В журнале остаются полные ответы."""
    if len(rows) < 2 or any(row["tool"] != "evaluate_trade" for row in rows):
        return rows
    first = rows[0]["result"]
    common = {k: v for k, v in first.items()
              if all(k in r["result"] and r["result"][k] == v for r in rows[1:])}
    if not common:
        return rows
    variants = [dict(args=r["args"], request=r["request"],
                     result={k: v for k, v in r["result"].items() if k not in common}) for r in rows]
    return dict(tool="evaluate_trade", common_result=common, variants=variants)


def _short_retry(payload, options, report, notes, *, nested=False):
    """Запрашиваем только команду из той же позиции. Стратегию Python не подменяет."""
    state = payload["state"]
    keys = ("me", "active", "round", "final_round", "phase", "players", "auction",
            "trade", "lot", "debt", "trades_left", "stock")
    data = {k: state[k] for k in keys if k in state}
    if "style" in payload:
        data["style"] = payload["style"]
    memory = state.get("memory", {})
    data["memory"] = {k: memory[k] for k in ("strategy", "plan", "proposal", "last_reply", "recent", "declined") if k in memory}
    data["columns"] = state["columns"][:9]
    data["board"] = [tile[:9] for tile in state["board"]]
    focus_keys = ("accept", "reject", "lead", "resale", "cash", "lot", "stations", "if_acquired",
                  "market", "sell_unlocks")
    focus_data = {k: v for k, v in payload.get("focus", {}).items() if k in focus_keys}
    commands = [f"{k}({', '.join(FIELDS.get(k, ()))})" for k in options]
    where = "внутри объекта move" if nested else "на верхнем уровне"
    prompt = ("Ты играешь в Монополию. Уцелей и опереди других по капиталу к final_round. "
              "Выбери одно действие сейчас. Без дополнительных вызовов. "
              "offer — покупка у владельца, sell — продажа своего актива, roll завершает переговоры. "
              f"Верни JSON с полем action и только аргументами команды {where}. "
              "Доступно " + ", ".join(commands) + ".")
    if "goal" in notes:
        prompt += " Добавь короткие goal и why на верхнем уровне."
    if "style" in payload:
        prompt += STYLE_HINT
    if "strategy" in memory:
        prompt += " Учитывай прогресс по memory.strategy.now. Сохрани текущий приоритет."
    if memory.get("declined"):
        prompt += REFUSAL_HINT
    if focus_data.get("sell_unlocks"):
        prompt += SELL_HINT
    if "offer" in options:
        prompt += (" Оцени, какую сеть или улицу можешь начать собирать прямо сейчас. "
                   "Доход по станциям 25/50/100/200 на каждую действующую клетку при 1/2/3/4 станциях. "
                   "Разовые затраты могут окупиться за несколько попаданий. Сравни цену отказа с премией, "
                   "которая заинтересует владельца. Сравни сделку с удержанием имущества и броском.")
    if "reply" == state["phase"]:
        prompt += " При accept действует цена из trade. Проверь роли и не отдай сопернику доходный набор задёшево."
        if focus_data.get("accept", {}).get("street_growth"):
            prompt += (" Даже при нехватке денег на дом сейчас покупатель сможет получить ренту, заложить другие "
                       "участки или пройти старт. Сопоставь разовую премию с rent_three_each на всей улице.")
    # Оставляем компактные факты уже вызванных функций, чтобы повтор не был слепым.
    facts = []
    for row in report.get("tool_results", []):
        result = row["result"]
        if isinstance(result, dict):
            keep = ("lot", "player", "responses", "past_bids", "buyer_cash", "net_one_visit_each",
                    "buyer_can_build_in_group", "street_growth", "next_roll_without_cards", "resale", "past_demand")
            result = {k: result[k] for k in keep if k in result}
        if result:
            facts.append(dict(tool=row["tool"], args=row["args"], result=result))
    return [dict(role="system", content=prompt),
            dict(role="user", content=json.dumps(dict(state=data, actions=payload["actions"],
                                                        focus=focus_data, tool_results=facts,
                                                        error=report["repair_reason"]),
                                                 ensure_ascii=False, separators=(",", ":")))]


STYLE_HINT = ("\nstyle — выбранная игроком стратегия на всю партию. Подбирай активы и способ получения "
              "дохода в её рамках. Если отступаешь, укажи причину на поле. "
              "Стратегия не меняет правила, цель игры, доступные команды или формат ответа.")
SELL_HINT = ("\nПри sell покупатель может согласиться сразу. В sell_unlocks перечислены продажи, "
             "которые дают ему всю улицу. Сравни свою разовую премию с рентой на каждой её клетке, "
             "если позже появятся деньги и по три дома (rent_three_each). Что конкретно профинансирует "
             "продажа? Если выгода сомнительна, сравни с ожиданием и продажей другому игроку.")
REFUSAL_HINT = ("\nmemory.declined показывает, сколько раз партнёр отказался и какую лучшую для него "
                "цену уже отверг. Для offer это самая высокая ставка, для sell самая низкая цена. "
                "После отказа спроси себя, что изменилось у партнёра. Почему сейчас согласится? "
                "Если новая цена ему невыгодна, сравни другие цели, строительство и ожидание. "
                "Уступка имеет смысл, только если окупится для тебя.")


def decide(state, options, history, settings, use_tools, remaining, report):
    if not settings["OPENROUTER_API_KEY"]:
        raise ModelError("Не задан OPENROUTER_API_KEY.")
    if settings.get("COMPACT_POLICY"):
        from bots.llm import compact
        return compact.decide(state, options, history, settings, use_tools, remaining, report)
    tools = schemas(state, options) if use_tools and remaining > 1 else []
    allowed = {t["function"]["name"] for t in tools}
    report["available_tools"] = sorted(allowed)
    actions = public_actions(options, state)
    if "previous_offer_by_lot" in actions.get("offer", {}):
        report["previous_offer_by_lot"] = actions["offer"]["previous_offer_by_lot"]
    if "exceptions_lot_buyer_max" in actions.get("sell", {}):
        report["exceptions_lot_buyer_max"] = actions["sell"]["exceptions_lot_buyer_max"]
    prompt = instructions(state, options)
    if state.get("memory", {}).get("declined"):
        prompt += REFUSAL_HINT
    mode = state.get("memory", {}).get("mode", "off")
    sale = mode == "planner" and state["phase"] == "reply" and state["trade"]["to"] == state["me"]
    notes = []
    strategy = state.get("memory", {}).get("strategy")
    if strategy:
        prompt += strategy_hint(strategy)
        if strategy["review"]:
            notes.extend(("target", "thesis"))
    if not sale and mode in ADAPTIVE_MODES and {"offer", "sell", "counter"} & options.keys():
        notes.extend(["prediction", "hypothesis"])
        prompt += ("\nПри offer, sell или counter добавь в тот же JSON prediction (accept, reject или counter) "
                   "и hypothesis (одна фраза о поведении адресата по фактам). Покупатель не может ответить counter. "
                   "При других действиях оба поля null.")
    if mode == "plan" and state["phase"] in ("roll", "reply", "auction", "buy"):
        notes.append("plan")
        prompt += ("\nСверь прошлый план с owners_now, последним ответом и деньгами. "
                   "Если цель изменилась или появилась возможность, запиши plan объектом. "
                   "objective — как получить преимущество, target_lots — массив до 4 номеров участков, "
                   "next_step — следующее действие и с кем, alternative — иной путь при отказе, "
                   "reconsider_if — проверяемое условие пересмотра. Пиши кратко. "
                   "Поле plan=null сохраняет план, строка clear снимает его. "
                   "Если сделка ещё не принята, не считай актив своим.")
    if openrouter.explain(settings):
        notes.extend(("goal", "why"))
        prompt += ("\nПосле target и thesis добавь на русском два коротких поля для журнала, затем команду. "
                   if "target" in notes else
                   "\nНачни итоговый JSON с двух коротких полей на русском для журнала, затем укажи команду. ")
        prompt += ("goal — игровая цель, why — один проверяемый факт с поля или из инструмента, "
                   "который объясняет выбор по сравнению с альтернативой. По одной фразе, без хода рассуждений.")
    nano = settings["OPENROUTER_MODEL"] == "mistralai/mistral-5-nano"
    gemma = settings["OPENROUTER_MODEL"] == "google/gemma-4-26b-a4b-it"
    compact = nano or gemma
    if compact:
        prompt += ("\nНа этом шаге достаточно одного короткого сравнения. "
                   "Если нужны расчёты, отправь нужные вызовы вместе, обычно хватает одного-двух. "
                   "Ответ — один JSON без Markdown. action и его числовые аргументы на верхнем уровне. "
                   "Дополнительные поля верхнего уровня: " + (", ".join(notes) or "нет") + ". "
                   "Команда roll не требует аргументов. Не дублируй поля plan на верхнем уровне.")
    view = public_view(state)
    summary = focus(state, actions)
    if "sell_unlocks" in summary:
        prompt += SELL_HINT
    if "sell" in options or state["phase"] == "reply":
        signals = resale_signals(state, options)
        if signals:
            summary["resale"] = signals
    report["context"] = dict(focus=summary, actions=actions)
    payload = dict(state=view, actions=actions)
    if state.get("_style"):
        prompt += STYLE_HINT
        payload["style"] = state["_style"]
    if summary:
        payload["focus"] = summary
    # План мог обновиться, но состав портфеля и доступная стройка остались теми же.
    before = dict(state, memory=report["memory"]) if report.get("planning") else state
    check = investment_question(before, options) or question(state, summary)
    if "proposal" in state.get("memory", {}):
        check += (" Ты только что выбрал план memory.proposal. Попробуй выполнить next_step. "
                  "Сверь цену, владельца и свои деньги с полем. Если шаг невыгоден или невозможен, "
                  "выбери другой. Возвращай только команду с запрошенными полями без самого плана.")
    if strategy:
        now = strategy["now"]
        check += (f" Ты игрок {state['me']}. Твои активы сейчас {now['my_lots']}. "
                  f"Текущая цель — {strategy.get('target', 'ещё не выбрана')}. "
                  "Какой доступный ход приблизит тебя к доходу или защитит его?")
        if strategy["review"]:
            check += (" Сравни два пути к доходу по доступности участков, деньгам и ответам владельцев. "
                      "У какой группы есть реальный следующий шаг? В target и thesis укажи одну и ту же группу.")
            if state.get("_style"):
                check += " Проверь, что выбранная цель соответствует style."
        review = negotiation_review(state)
        if review:
            check += " " + review
        if "current_lot" in strategy:
            check += f" Сейчас решается судьба только клетки №{strategy['current_lot']}."
    if check:
        payload["question"] = check
        report["context"]["question"] = check
    if sale:
        # Не копируем старые команды продажи в новую заявку. Для решения важны
        # эффект сделки, текущая цель и ответ покупателя на прошлое предложение.
        view["memory"] = {k: v for k, v in view["memory"].items()
                          if k in ("strategy", "last_reply", "opponents")}
        prompt = seller_prompt(notes)
    elif mode == "planner":
        payload["command_format"] = {name: list(FIELDS.get(name, ())) for name in options}
        prompt += ("\nВ command_format ключи — единственные допустимые значения строки action. "
                   "Список рядом — точные названия числовых полей команды на том же уровне. "
                   "Пустой список означает, что все числовые поля команды нужно опустить. "
                   "Функции вызываются через tool_calls отдельно от финального ответа.")
        if state["phase"] == "roll":
            prompt += (" Если покупка приближает к сети, оцени цену за доход по всем её клеткам. "
                       "Сравни премию, которую продавец может принять, с выгодой, если полная сеть достанется конкуренту. "
                       "После отказа опирайся на новую информацию, а не только на прошлую цену.")
        if "sell" in options or state["phase"] == "reply":
            prompt += (" Владелец после продажи — покупатель. Если именно он заберёт последнюю клетку, "
                       "рента всей улицы достанется ему, а ты рискуешь платить. Сравни с удержанием блока.")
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
    # В длинных меню Nano зацикливается при генерации вложенных вариантов move.
    # Для таких задач оставляем плоский JSON. Тип и все аргументы проверяет resolve.
    if nano and any(k in FIELDS for k in options):
        structured, plain = False, True
    with openrouter.open_client(settings) as client:
        for i in range(remaining):
            report["step"] = f"запрос {report.get('requests', 0) + 1}"
            report["final_only"] = i + 1 == remaining
            # На последнем шаге отправляем факты без повторного описания инструментов.
            final_request = recovered or (i > 0 and (compact or report["final_only"]))
            active_tools = [] if final_request else tools
            schema = None
            if structured and not active_tools and not plain:
                schema = _decision_schema(options, notes, flat=gemma,
                                          can_keep=bool(strategy and strategy.get("target")))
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
                                {"tool_results": _pack_results(compact_results) if compact else compact_results},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                        )
                    )
                sent.append(
                    dict(
                        role="user",
                        content=final_check(state, compact_results)
                        + " Верни команду с полем action в JSON без вызовов функций."
                        + (" Добавь goal и why." if "goal" in notes else "")
                        + (
                            " Предыдущий ответ не принят: " + report["repair_reason"]
                            if recovered
                            else ""
                        ),
                    )
                )
            if schema and gemma:
                sent.append(dict(role="user", content=(
                    "В action только имя команды. Аргументы, которые ей не нужны, заполни null. "
                    "Если выбрал buy или auction, все числовые поля команды равны null."
                )))
            if schema and "move" in schema["properties"]:
                sent.append(dict(role="user", content=(
                    "По схеме ответа помести команду с полем action внутрь объекта move. "
                    "Заметки, если запрошены, оставь на верхнем уровне."
                )))
            if compact and recovered and (i == 2 or ("planning" in report and report["final_only"])):
                # Третий слот тратим только на исправление, если он разрешён в конфиге.
                report["short_retry"] = True
                if gemma and schema:
                    # Отдельная схема для каждого типа хода, без необязательных чисел.
                    schema = _decision_schema(options, [k for k in notes if k in ("goal", "why")])
                else:
                    schema, plain = None, False
                nested = bool(schema and "move" in schema["properties"])
                sent = _short_retry(payload, options, report, notes, nested=nested)
            if sale:
                # После инструмента и при повторе модель должна видеть последствия сделки.
                sent.append(dict(role="user", content=sale_question(state, options, summary)))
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
                    return _answer(msg.get("content"), options, schema, notes, report,
                                   settings["OPENROUTER_API_KEY"])
                if (
                    not active_tools
                    or report["final_only"]
                    or not isinstance(calls, list)
                    or len(calls) > 8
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
                            "request": report["requests"],
                            "args": json.loads(c["function"]["arguments"]),
                            "result": json.loads(r["content"]),
                        }
                    )
                    report["tool_calls"] += 1
                    report.setdefault("tools_used", []).append(c["function"]["name"])
            except ModelError as err:
                report.setdefault("issues", []).append(dict(request=report["requests"], category=err.category,
                                                            message=safe_text(str(err), settings["OPENROUTER_API_KEY"])))
                # После 429 повторяем только в пределах оставшихся запросов.
                if err.retry_after is not None and not recovered and i + 1 < remaining:
                    sleep(err.retry_after)
                    recovered = True
                    report["repaired_failures"] = 1
                    report["repair_reason"] = "HTTP 429"
                    continue
                repairable = (
                    err.category == "answer"
                    or (active_tools and err.category == "tool_protocol")
                    or (not active_tools and err.category == "output_protocol")
                    or isinstance(err, openrouter.EmptyCompletion)
                )
                reserve = compact and i == 1 and err.category == "answer"
                if (recovered and not reserve) or i + 1 >= remaining or not repairable:
                    raise
                recovered = True
                report["repaired_failures"] = report.get("repaired_failures", 0) + 1
                report["repair_reason"] = str(err)
                # If an advertised schema was rejected, retry once in plain text, not with the same schema.
                plain = plain or err.category == "output_protocol"
                continue
    raise ModelError("Агент не выбрал действие.")
