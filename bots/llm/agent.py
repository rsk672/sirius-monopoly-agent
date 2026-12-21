"""Решения через OpenRouter с общим лимитом, проверкой ответа и диагностикой."""

import json
import os
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from time import monotonic

from bots.llm.diagnostics import ModelError, api_error, http_error, log, network_error, safe_text
from bots.llm.tools import TOOL, purchase_summary, rent_risk


# Эти значения можно переопределить в bots/llm/.env или в окружении.
ENV_FILE = Path(__file__).with_name(".env")
DEFAULTS = {
    "OPENROUTER_API_KEY": "",
    "OPENROUTER_URL": "https://openrouter.ai/api/v1/chat/completions",
    "OPENROUTER_MODEL": "openrouter/free",
    "OPENROUTER_PROVIDER": "",
    "OPENROUTER_REASONING": "false",
    "OPENROUTER_TIMEOUT": "8",
    "OPENROUTER_MAX_TOKENS": "",
    "OPENROUTER_MAX_REQUESTS": "3",
}
JSON_INSTRUCTION = """Return one compact JSON object. Every value must be an unquoted non-negative integer.
Use digits only, no decimals, fractions, exponents, calculations or text."""
PROMPT = """Monopoly. Complete sets, block rivals, avoid insolvency.
bad_rolls = unaffordable street rents after buying, out of 36 rolls.
Reply {"choice":0} to buy or {"choice":1} to auction."""
RESERVE_PROMPT = """Monopoly. Pick the base cash reserve to keep after purchases for this game.
Balance early expansion against taxes and rent. Use only the key "reserve",
with an integer value from 0 to starting_cash.
On review, adjust the current reserve using cash, assets and rival rent risk."""
AUCTION_PROMPT = """Monopoly. Set one bidding ceiling for this auction. Consider set completion,
blocking rivals and keeping a cash reserve. Use only the key "max_bid" with an integer from 0 to cash.
Zero means pass."""
CHOICE_PROMPT = """Monopoly. Choose one numbered option. Complete sets, block rivals, keep cash for rent.
offer means buy from another player; sell means sell to buyer. In reply, trade.buyer pays the seller.
In debt raise the shortfall with minimal lost rent. Before rolling, invest or trade if worthwhile.
Set "choice" to the integer option number, not the lot id."""


def _settings() -> dict[str, str]:
    """Один снимок настроек на решение, включая возможный второй запрос."""
    settings = DEFAULTS.copy()
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            name = name.strip()
            if sep and name in settings:
                settings[name] = value.strip().strip("'\"").strip() or DEFAULTS[name]
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError) as error:
        log.warning("Не удалось прочитать bots/llm/.env (%s). Используем окружение.", type(error).__name__)
    return {name: os.getenv(name, "").strip() or value for name, value in settings.items()}


def _integer_format(fields):
    """Groq требует, чтобы в строгой схеме все перечисленные поля были обязательными."""
    schema = {
        "type": "object",
        "properties": {field: {"type": "integer"} for field in fields},
        "required": list(fields),
        "additionalProperties": False,
    }
    return {"type": "json_schema", "json_schema": {
        "name": "game_decision", "strict": True, "schema": schema,
    }}


def _chat(messages, settings, use_tools, timeout, report, fields):
    provider = settings["OPENROUTER_PROVIDER"]
    model = settings["OPENROUTER_MODEL"]
    groq_oss = provider.lower() == "groq" and model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b")
    # У GPT-OSS на Groq минимальный режим — low. Скрытые токены тоже
    # расходуют max_tokens, поэтому оставляем место для самой команды.
    reasoning = groq_oss or settings["OPENROUTER_REASONING"].lower() in ("1", "true", "yes")
    raw = settings["OPENROUTER_MAX_TOKENS"]
    if raw and (not raw.isdecimal() or len(raw) > 6 or int(raw) == 0):
        raise ModelError("OPENROUTER_MAX_TOKENS должен быть целым числом от 1 до 999999.")
    max_tokens = int(raw) if raw else (2048 if reasoning else 128)
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens}
    # Строгая схема Groq несовместима с вызовом инструментов.
    if groq_oss and not use_tools:
        payload["response_format"] = _integer_format(fields)
    elif not groq_oss:
        payload["response_format"] = {"type": "json_object"}
    if reasoning:
        payload["reasoning"] = {"effort": "low", "exclude": True}
    if provider:
        payload["provider"] = {"only": [provider], "allow_fallbacks": False}
    if use_tools:
        payload["tools"] = [TOOL]
        payload["tool_choice"] = "none" if messages[-1]["role"] == "tool" else "auto"
    # При HTTP 400 полезно видеть реально отправленные параметры, даже если
    # OpenRouter скрыл причину отказа. Текст сообщений в лог не попадает.
    report["params"] = (f"response_format={payload.get('response_format', {}).get('type', 'off')} "
                        f"reasoning={'low' if reasoning else 'off'} tools={use_tools} max_tokens={max_tokens}")
    request = Request(settings["OPENROUTER_URL"], data=json.dumps(payload, ensure_ascii=False).encode(),
                      headers={"Content-Type": "application/json"})
    if request.type != "https" or not request.host:
        raise ModelError("В OPENROUTER_URL нужен полный HTTPS-адрес.")
    key = settings["OPENROUTER_API_KEY"]
    request.add_unredirected_header("Authorization", "Bearer " + key)
    # Считаем и неуспешные попытки, включая запрос после инструмента.
    report["requests"] += 1
    with urlopen(request, timeout=timeout) as response:
        try:
            data = json.load(response)
        except ValueError as error:
            raise ModelError("Сервер вернул не JSON. Проверь OPENROUTER_URL и прокси.") from error

    if not isinstance(data, dict):
        raise ModelError("В ответе API ожидался объект JSON.")
    usage = data.get("usage")
    if isinstance(usage, dict):
        details = usage.get("completion_tokens_details")
        internal = details.get("reasoning_tokens") if isinstance(details, dict) else None
        if type(internal) is int:
            report["reasoning_tokens"] = report.get("reasoning_tokens", 0) + internal
        if type(usage.get("total_tokens")) is int:
            report["tokens"] = report.get("tokens", 0) + usage["total_tokens"]
            log.info("OpenRouter · %s · токенов %d%s", report["step"], usage["total_tokens"],
                     f" · из них на рассуждения {internal}" if type(internal) is int else "")
    if data.get("error"):
        raise api_error(data["error"])
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ModelError("В ответе OpenRouter отсутствует choices[0].")
    choice = choices[0]
    if choice.get("error"):
        raise api_error(choice["error"])

    # При автоматическом выборе сохраняем фактическую модель для диагностики.
    for field in ("model", "provider"):
        if isinstance(data.get(field), str):
            report[field] = safe_text(data[field], key)
    finish = choice.get("finish_reason")
    if finish == "content_filter":
        raise ModelError("Ответ заблокирован фильтром провайдера.")
    message = choice.get("message")
    if finish == "length":
        # На границе лимита провайдер иногда успевает вернуть целую команду.
        # Она пройдёт обычную проверку JSON, цены и доступности хода в _ask.
        report["token_limit"] = max_tokens
        if not isinstance(message, dict) or message.get("tool_calls"):
            raise ModelError("Не получена полная команда.")
    if not isinstance(message, dict):
        raise ModelError("Нет объекта choices[0].message в ответе OpenRouter.")
    if message.get("refusal"):
        raise ModelError("Модель отказалась выполнить запрос.")
    if not message.get("content") and not message.get("tool_calls"):
        detail = f"finish_reason={finish}" if isinstance(finish, str) else ""
        raise ModelError("Пустой ответ модели (message.content).", detail)
    return message


def _tool_id(calls, use_tools):
    if not use_tools:
        raise ModelError("Модель запросила инструмент при use_tools=false.")
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        raise ModelError("Ожидался один вызов инструмента rent_risk.")
    call = calls[0]
    function = call.get("function")
    if not isinstance(function, dict) or call.get("type") != "function" or function.get("name") != "rent_risk":
        raise ModelError("Модель запросила неизвестный инструмент. Доступен только rent_risk.")
    if not isinstance(call.get("id"), str) or not call["id"]:
        raise ModelError("У вызова rent_risk отсутствует идентификатор.")
    try:
        args = json.loads(function.get("arguments"))
    except (ValueError, TypeError) as error:
        raise ModelError("Аргументы rent_risk не являются JSON.") from error
    if args != {}:
        raise ModelError("Инструмент rent_risk не принимает аргументов.")
    return call["id"]


def _json_reply(message):
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ModelError("В message.content нет текста ответа.")
    content = content.strip()
    # В текстовом режиме допустим один блок JSON без сопроводительного текста.
    header, _, body = content.partition("\n")
    if header.strip().lower() in ("```", "```json") and body.endswith("```"):
        content = body[:-3].strip()
    try:
        reply = json.loads(content)
    except json.JSONDecodeError as error:
        raise ModelError(f"Ответ модели не является JSON (строка {error.lineno}, столбец {error.colno}).") from error
    if not isinstance(reply, dict):
        raise ModelError("Модель должна вернуть один объект JSON.")
    # Проверяем и ответы без строгой схемы. Не округляем цену или номер действия.
    if any(type(value) is not int or value < 0 for value in reply.values()):
        raise ModelError("Каждое значение должно быть целым числом от нуля без кавычек и дробной части.")
    return reply


def _reserve(result, cash):
    if not isinstance(result, dict) or result.keys() != {"reserve"}:
        raise ModelError('Для резерва нужен объект с единственным полем "reserve".')
    value = result["reserve"]
    if type(value) is not int or not 0 <= value <= cash:
        raise ModelError(f"Резерв должен быть целым числом от 0 до {cash}.")
    return value


def decide(view: dict, use_tools: bool = False, *, report=None, requests_used=0) -> dict | None:
    """Решение о покупке. В отчёте нет ключа, запроса и содержимого ответа."""
    if report is None:
        report = {}
    report["requests"] = 0
    if len(view["choices"]) < 2:
        return {"type": view["choices"][0]} if view["choices"] else None

    report.update(round=view["round"], player=view["me"], lot=view["lot"]["id"])
    context = f"раунд {report['round']} · игрок {report['player']} · клетка {report['lot']}"
    options = {i: {"type": kind} for i, kind in enumerate(("buy", "auction")) if kind in view["choices"]}
    return _ask(purchase_summary(view, use_tools), context, report, requests_used,
                prompt=PROMPT, validate=lambda reply: _choice(reply, options),
                tool_view=view if use_tools else None)


def choose_reserve(opening: dict, *, report, requests_used=0) -> int | None:
    """Выбор и пересмотр резерва без инструментов, в рамках общего лимита."""
    report["requests"] = 0
    context = f"игрок {opening['seat']} · выбор резерва"
    if "round" in opening:
        context = f"раунд {opening['round']} · игрок {opening['seat']} · пересмотр резерва"
    return _ask(opening, context, report, requests_used, prompt=RESERVE_PROMPT,
                fields=("reserve",), validate=lambda reply: _reserve(reply, opening["starting_cash"]))


def _bid(reply, cash):
    if not isinstance(reply, dict) or reply.keys() != {"max_bid"}:
        raise ModelError('Для аукциона ожидается только поле "max_bid".')
    limit = reply["max_bid"]
    if type(limit) is not int or not 0 <= limit <= cash:
        raise ModelError(f"Предел ставки должен быть целым числом от 0 до {cash}.")
    return limit


def _choice(reply, options):
    """Собираем команду из разрешённого варианта. Модель может задать только цену."""
    index = reply.get("choice") if isinstance(reply, dict) else None
    if type(index) is not int or index not in options:
        raise ModelError("Модель выбрала недоступный вариант действия.")
    option = options[index]
    action = {key: option[key] for key in ("type", "lot", "buyer") if key in option}
    if "price_range" in option:
        low, high = option["price_range"]
        price = reply.get("price")
        if reply.keys() != {"choice", "price"} or type(price) is not int or not low <= price <= high:
            raise ModelError(f"Нужна целая цена сделки от {low} до {high}.")
        action["price"] = price
    elif reply.keys() != {"choice"}:
        # В смешанном списке обязательное поле price равно нулю для ходов без цены.
        priced = any("price_range" in item for item in options.values())
        if not priced or reply.keys() != {"choice", "price"} or reply["price"] != 0:
            raise ModelError("Для этого варианта цена не предусмотрена.")
    return action


def choose_strategy(view, *, report, requests_used):
    """Один запрос на выбор действия либо на предел ставки для всего аукциона."""
    topics = {"auction": "аукцион", "roll": "перед броском", "reply": "ответ на сделку",
              "debt": "погашение долга", "transfer": "переход залога"}
    phase = view["phase"]
    report.update(round=view["round"], player=view["me"], topic=topics[phase], requests=0)
    context = f"раунд {view['round']} · игрок {view['me']} · {topics[phase]}"
    if phase == "auction":
        report["lot"] = view["lot"]
        return _ask(view, f"{context} · клетка {view['lot']}", report, requests_used,
                    prompt=AUCTION_PROMPT, fields=("max_bid",), validate=lambda reply: _bid(reply, view["cash"]))
    if phase in ("reply", "transfer"):
        report["lot"] = view["trade"]["lot"]
    fields = ("choice",)
    prompt = CHOICE_PROMPT
    if any("price_range" in option for option in view["options"].values()):
        fields = ("choice", "price")
        prompt += ' Include "price" within the chosen price_range, or 0 if the option has no price_range.'
    return _ask(view, context, report, requests_used, prompt=prompt, fields=fields,
                validate=lambda reply: _choice(reply, view["options"]))


def _ask(summary, context, report, requests_used, *, prompt, validate, fields=("choice",), tool_view=None):
    settings = _settings()
    report.pop("token_limit", None)
    key = settings["OPENROUTER_API_KEY"]
    report.update(model=safe_text(settings["OPENROUTER_MODEL"], key),
                  provider=safe_text(settings["OPENROUTER_PROVIDER"], key) or "авто", step="настройки")
    source = "окружения" if os.getenv("OPENROUTER_API_KEY", "").strip() else "bots/llm/.env"
    start = monotonic()
    try:
        limit = settings["OPENROUTER_MAX_REQUESTS"]
        if not limit.isdecimal() or len(limit) > 6:
            raise ModelError("OPENROUTER_MAX_REQUESTS должен быть целым числом от 0 до 999999.")
        remaining = int(limit) - requests_used
        if remaining <= 0:
            report["skipped"] = f"достигнут лимит запросов на партию ({limit})"
            return None
        if not key:
            report["error"] = "Нет OPENROUTER_API_KEY. Проверь bots/llm/.env."
            log.warning("%s · %s", context, report["error"])
            return None

        # Для инструмента нужны два запроса. При остатке в один сразу передаём риск.
        use_tools = tool_view is not None and remaining >= 2
        if tool_view is not None and not use_tools:
            summary = purchase_summary(tool_view)
        messages = [
            {"role": "system", "content": f"{prompt}\n{JSON_INSTRUCTION}"},
            {"role": "user", "content": json.dumps(summary, separators=(",", ":"))},
        ]
        raw = settings["OPENROUTER_TIMEOUT"]
        if not raw.isdecimal() or len(raw) > 3 or not 1 <= int(raw) <= 120:
            raise ModelError("OPENROUTER_TIMEOUT должен быть целым числом от 1 до 120 секунд.")
        timeout = int(raw)
        report["step"] = "запрос 1"
        log.info("%s · OpenRouter · %s / %s · ключ из %s · тайм-аут %d с",
                 context, report["model"], report["provider"], source, timeout)
        message = _chat(messages, settings, use_tools, timeout, report, fields)
        if message.get("tool_calls"):
            report["step"] = "вызов инструмента"
            tool_id = _tool_id(message["tool_calls"], use_tools)
            # Сохраняем исходное сообщение с tool_calls и reasoning_details.
            messages.append(message)
            messages.append({"role": "tool", "tool_call_id": tool_id,
                             "content": json.dumps(rent_risk(tool_view))})
            report["step"] = "запрос 2 после rent_risk"
            log.info("%s · %s", context, report["step"])
            message = _chat(messages, settings, use_tools, timeout, report, fields)
            if message.get("tool_calls"):
                raise ModelError("Модель повторно запросила инструмент вместо решения.")

        report["step"] = "проверка ответа"
        result = validate(_json_reply(message))
    except HTTPError as error:
        failure = http_error(error)
    except (OSError, HTTPException) as error:
        failure = network_error(error, timeout)
    except ModelError as error:
        failure = error
        if "token_limit" in report:
            failure = ModelError(f"Ответ обрезан по лимиту токенов (max_tokens={report['token_limit']}).",
                                 str(error))
    except ValueError:
        failure = ModelError("Не удалось сформировать запрос. Проверь OPENROUTER_URL и формат ключа.")
    else:
        report["ms"] = round((monotonic() - start) * 1000)
        if isinstance(result, dict):
            report["decision"] = " · ".join([result["type"]] + [
                f"{label} {result[key]}" for key, label in
                (("lot", "клетка"), ("buyer", "покупатель"), ("price", "цена")) if key in result
            ])
        elif summary.get("phase") == "auction":
            report["decision"] = f"предел ставки {result} $"
        if "decision" in report:
            log.info("%s · %s / %s · %d мс · решение %s", context, report["model"],
                     report["provider"], report["ms"], report["decision"])
        return result

    report["ms"] = round((monotonic() - start) * 1000)
    report["error"] = str(failure)
    detail = safe_text(failure.detail, key)
    params = report.get("params", "")
    log.error("%s · %s / %s · %s · %d мс · %s%s%s", context, report["model"], report["provider"],
              report["step"], report["ms"], report["error"], f" · {detail}" if detail else "",
              f" · {params}" if params else "")
    return None
