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

# Общая стратегия «Мудрого бота» (AnalyzingBot). Для экономии токенов
# добавляем к ней только правила текущей фазы.
BASE_PROMPT = """Play Monopoly like AnalyzingBot. Buy aggressively while solvent. Complete your districts
and block rivals from finishing theirs. Keep a cash buffer for rent and taxes."""
JSON_INSTRUCTION = """Return only one compact JSON object. Every value must be an unquoted non-negative integer.
Use digits only, no decimals, fractions, exponents, calculations or explanations."""
PURCHASE_PROMPT = """Prefer buying when cash_after covers reserve. Weigh set completion and blocking
against bad_rolls (unaffordable street rents after buying, out of 36 rolls).
Reply {"choice":0} to buy or {"choice":1} to auction."""
RESERVE_PROMPT = """Pick a modest base reserve so you can still expand. On review, use a quarter of
the highest rival max_rent, bounded to 50-150, as a guide. Adjust for cash and assets.
Use only the key "reserve" with a value from 0 to starting_cash."""
AUCTION_PROMPT = """Set one ceiling for this auction. The bot bids in steps of 1.
Use value + 10 as a guide, up to 150% of value + 20 to complete or block a district.
In set_owners, -1 means unowned. Use only the key "max_bid" with a value from 0 to cash. Zero means pass."""
PHASE_PROMPTS = {
    "roll": """First offer to buy the last missing lot near its value if you can keep reserve.
Then redeem to unlock a district, build for the largest rent gain per cost (aim for three houses),
then redeem other lots or roll. Avoid selling a rival their last missing lot.
In set_owners, -1 means unowned.""",
    "reply": """The buyer pays the seller. When selling, refuse to complete a rival's district.
Seek at least 150% of value, or 200% if you own other lots there. When buying,
pay up to 140% to complete a district only if reserve remains after price and interest.""",
    "debt": """Raise the shortfall one action at a time. Minimize lost_rent per dollar of proceeds.
Mortgage isolated lots first. Protect full sets (mine_in_set equals set_size).
Prefer mortgages over selling buildings. Sell a whole group last.""",
    "transfer": """Redeem if cash after cost covers reserve plus 50, or just reserve for a complete
district. Otherwise keep the mortgage.""",
}
CHOICE_PROMPT = """Choose one available option. Use its number as "choice", e.g. {"choice":0} for option 0.
Do not return the lot id or other option details."""
TRADE_PROMPT = """For offer or sell, return just "choice" to use the listed default_price.
Only add "price" to propose another amount within that option's inclusive price_range."""
COUNTER_PROMPT = """For counter, include both "choice" and an integer "price" inside its inclusive price_range.
For accept or reject, return only "choice"."""


class EmptyCompletion(ModelError):
    """Провайдер сообщил stop, но не прислал ни команды, ни вызова инструмента."""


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


def _chat(messages, settings, use_tools, timeout, report):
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
    # Groq иногда отклоняет уже сгенерированный ответ GPT-OSS с HTTP 400
    # (Parsing failed). Задаём формат в промпте и проверяем JSON локально.
    if not groq_oss:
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
    content = message.get("content")
    if isinstance(content, list) and all(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        for part in content
    ):
        content = "".join(part["text"] for part in content)
        message = {**message, "content": content}
    empty = content is None or (isinstance(content, str) and not content.strip())
    if empty and not message.get("tool_calls"):
        detail = f"finish_reason={finish}" if isinstance(finish, str) else ""
        error = EmptyCompletion if finish == "stop" else ModelError
        raise error("Пустой ответ модели (message.content).", detail)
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
    # Проверяем ответы всех провайдеров. Не округляем цену или номер действия.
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
                prompt=PURCHASE_PROMPT, validate=lambda reply: _choice(reply, options),
                tool_view=view if use_tools else None)


def choose_reserve(opening: dict, *, report, requests_used=0) -> int | None:
    """Выбор и пересмотр резерва без инструментов, в рамках общего лимита."""
    report["requests"] = 0
    context = f"игрок {opening['seat']} · выбор резерва"
    if "round" in opening:
        context = f"раунд {opening['round']} · игрок {opening['seat']} · пересмотр резерва"
    return _ask(opening, context, report, requests_used, prompt=RESERVE_PROMPT,
                validate=lambda reply: _reserve(reply, opening["starting_cash"]))


def _bid(reply, cash):
    if not isinstance(reply, dict) or reply.keys() != {"max_bid"}:
        raise ModelError('Для аукциона ожидается только поле "max_bid".')
    limit = reply["max_bid"]
    if type(limit) is not int or not 0 <= limit <= cash:
        raise ModelError(f"Предел ставки должен быть целым числом от 0 до {cash}.")
    return limit


def _choice(reply, options):
    """Лот, участника и базовую цену берём из показанного модели варианта."""
    index = reply.get("choice") if isinstance(reply, dict) else None
    if type(index) is not int or index not in options:
        raise ModelError("Модель выбрала недоступный вариант действия.")
    if reply.keys() - {"choice", "price"}:
        raise ModelError("В ответе на выбор действия есть посторонние поля.")
    option = options[index]
    action = {key: option[key] for key in ("type", "lot", "buyer") if key in option}
    # Цена управляет только сделкой. Лишнее целое price (например, стоимость
    # постройки) не меняет выбранный ход и не передаётся в движок.
    if "price_range" in option:
        low, high = option["price_range"]
        price = reply.get("price", option.get("default_price"))
        if "default_price" in option and type(price) is int and not low <= price <= high:
            # При ошибке в сумме сохраняем выбранную сделку на показанных условиях.
            price = option["default_price"]
            log.info("Вариант %d · цена вне диапазона %d–%d · использована цена из списка %d $",
                     index, low, high, price)
        if type(price) is not int or not low <= price <= high:
            raise ModelError(f"Нужна целая цена сделки от {low} до {high}.")
        action["price"] = price
    return action


def choose_strategy(view, *, report, requests_used):
    """Выбираем действие из списка либо предел ставки для всего аукциона."""
    topics = {"auction": "аукцион", "roll": "перед броском", "reply": "ответ на сделку",
              "debt": "погашение долга", "transfer": "переход залога"}
    phase = view["phase"]
    report.update(round=view["round"], player=view["me"], topic=topics[phase], requests=0)
    context = f"раунд {view['round']} · игрок {view['me']} · {topics[phase]}"
    if phase == "auction":
        report["lot"] = view["lot"]
        return _ask(view, f"{context} · клетка {view['lot']}", report, requests_used,
                    prompt=AUCTION_PROMPT, validate=lambda reply: _bid(reply, view["cash"]))
    if phase in ("reply", "transfer"):
        report["lot"] = view["trade"]["lot"]
    prompt = f"{PHASE_PROMPTS[phase]}\n{CHOICE_PROMPT}"
    if any("price_range" in option for option in view["options"].values()):
        prompt += "\n" + (TRADE_PROMPT if phase == "roll" else COUNTER_PROMPT)
    return _ask(view, context, report, requests_used, prompt=prompt,
                validate=lambda reply: _choice(reply, view["options"]))


def _ask(summary, context, report, requests_used, *, prompt, validate, tool_view=None):
    settings = _settings()
    report.pop("token_limit", None)
    report.pop("retried_empty", None)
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
            {"role": "system", "content": f"{BASE_PROMPT}\n{prompt}\n{JSON_INSTRUCTION}"},
            {"role": "user", "content": json.dumps(summary, separators=(",", ":"))},
        ]
        raw = settings["OPENROUTER_TIMEOUT"]
        if not raw.isdecimal() or len(raw) > 3 or not 1 <= int(raw) <= 120:
            raise ModelError("OPENROUTER_TIMEOUT должен быть целым числом от 1 до 120 секунд.")
        timeout = int(raw)
        report["step"] = "запрос 1"
        log.info("%s · запрос к OpenRouter · %s / %s · ключ из %s",
                 context, report["model"], report["provider"], source)
        try:
            message = _chat(messages, settings, use_tools, timeout, report)
        except EmptyCompletion:
            # Только для выбора из списка. Одиночная проверка покупки, вызов
            # инструмента и настройка резерва сохраняют прежний бюджет.
            if remaining < 2 or not summary.get("options"):
                raise
            report["retried_empty"] = True
            report["step"] = "запрос 2 после пустого ответа"
            log.warning("%s · пустой ответ (finish_reason=stop) · повторяем один раз", context)
            messages[0]["content"] += '\nYour final answer must include the selected option number as "choice".'
            message = _chat(messages, settings, False, timeout, report)
        if message.get("tool_calls"):
            report["step"] = "вызов инструмента"
            tool_id = _tool_id(message["tool_calls"], use_tools)
            # Сохраняем исходное сообщение с tool_calls и reasoning_details.
            messages.append(message)
            messages.append({"role": "tool", "tool_call_id": tool_id,
                             "content": json.dumps(rent_risk(tool_view))})
            report["step"] = "запрос 2 после rent_risk"
            log.info("%s · %s", context, report["step"])
            message = _chat(messages, settings, use_tools, timeout, report)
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
