"""Решения через OpenRouter с общим лимитом, проверкой ответа и диагностикой."""

import json
import os
from pathlib import Path
from time import monotonic

from bots.llm.diagnostics import ModelError, log, safe_text
from bots.llm.openrouter import EmptyCompletion, chat, open_client
from bots.llm.strategy import purchase_summary
from bots.llm.tools import available_tools, tool_results


# Эти значения можно переопределить в bots/llm/.env или в окружении.
ENV_FILE = Path(__file__).with_name(".env")
DEFAULTS = {
    "OPENROUTER_API_KEY": "",
    "OPENROUTER_URL": "https://openrouter.ai/api/v1",
    "OPENROUTER_MODEL": "openrouter/free",
    "OPENROUTER_PROVIDER": "",
    "OPENROUTER_REASONING": "false",
    "OPENROUTER_USE_TOOLS": "false",
    "OPENROUTER_FAST_MODE": "false",
    "OPENROUTER_TIMEOUT": "8",
    "OPENROUTER_MAX_TOKENS": "",
    "OPENROUTER_MAX_REQUESTS": "200",
}

# Общая стратегия «Мудрого бота» (AnalyzingBot). Для экономии токенов
# добавляем к ней только правила текущей фазы.
BASE_PROMPT = """Play Monopoly. Buy aggressively while solvent. Complete your districts
and block rivals from finishing theirs. Keep a cash buffer for rent and taxes."""
JSON_INSTRUCTION = """The final answer must be one compact JSON object. Every value must be an unquoted non-negative integer.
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


def _settings() -> dict[str, str]:
    """Один снимок настроек на решение, включая возможный второй запрос."""
    settings = DEFAULTS.copy()
    explicit_limit = False
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            name = name.strip()
            if sep and name in settings:
                settings[name] = value.strip().strip("'\"").strip() or DEFAULTS[name]
                if name == "OPENROUTER_MAX_REQUESTS" and value.strip():
                    explicit_limit = True
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError) as error:
        log.warning("Не удалось прочитать bots/llm/.env (%s). Используем окружение.", type(error).__name__)
    settings = {name: os.getenv(name, "").strip() or value for name, value in settings.items()}
    if (settings["OPENROUTER_FAST_MODE"].lower() in ("1", "true", "yes") and not explicit_limit
            and not os.getenv("OPENROUTER_MAX_REQUESTS", "").strip()):
        settings["OPENROUTER_MAX_REQUESTS"] = "8"
    return settings


def tools_enabled():
    """Значение по умолчанию для нового бота, в том числе в браузере."""
    return _settings()["OPENROUTER_USE_TOOLS"].lower() in ("1", "true", "yes")


def fast_mode_enabled():
    return _settings()["OPENROUTER_FAST_MODE"].lower() in ("1", "true", "yes")


def fast_request_available(requests_used, *, early=False):
    """No API if disabled or exhausted; reserve two calls for later decisions."""
    settings = _settings()
    limit = settings["OPENROUTER_MAX_REQUESTS"]
    if not limit.isdecimal() or len(limit) > 6 or not settings["OPENROUTER_API_KEY"]:
        return False
    # The explicit .env limit remains authoritative; fast mode also imposes
    # an early-phase budget to avoid wasting every request in the opening.
    return requests_used < (max(0, int(limit)-min(2, int(limit)//3)) if early else int(limit))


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


def choose_strategy(view, *, report, requests_used, tool_view=None):
    """Выбираем действие из списка либо предел ставки для всего аукциона."""
    topics = {"auction": "аукцион", "roll": "перед броском", "reply": "ответ на сделку",
              "debt": "погашение долга", "transfer": "переход залога"}
    phase = view["phase"]
    report.update(round=view["round"], player=view["me"], topic=topics[phase], requests=0)
    context = f"раунд {view['round']} · игрок {view['me']} · {topics[phase]}"
    if phase == "auction":
        report["lot"] = view["lot"]
        return _ask(view, f"{context} · клетка {view['lot']}", report, requests_used,
                    prompt=AUCTION_PROMPT, tool_view=tool_view, validate=lambda reply: _bid(reply, view["cash"]))
    if phase in ("reply", "transfer"):
        report["lot"] = view["trade"]["lot"]
    prompt = f"{PHASE_PROMPTS[phase]}\n{CHOICE_PROMPT}"
    if view.get("fast_mode"):
        prompt += "\nOption 0 is the trusted Python policy. Deviate only for concrete strategic upside. Compare rent gain, district completion, opponent blocking and liquidity. Never spend the reserve unnecessarily."
    if any("price_range" in option for option in view["options"].values()):
        prompt += "\n" + (TRADE_PROMPT if phase == "roll" else COUNTER_PROMPT)
    return _ask(view, context, report, requests_used, prompt=prompt, tool_view=tool_view,
                validate=lambda reply: _choice(reply, view["options"]))


def _ask(summary, context, report, requests_used, *, prompt, validate, tool_view=None, _retrying_tool_error=False):
    settings = _settings()
    report.pop("token_limit", None)
    report.pop("retried_empty", None)
    report.pop("tools_used", None)
    report.pop("retried_tool_error", None)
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

        # Снимок для локальных расчётов не отправляем вместе с краткой сводкой.
        tools = available_tools(tool_view) if tool_view is not None and remaining >= 2 else []
        if tools:
            prompt += "\nUse tools only if needed, each at most once in a single batch. Then give the final JSON."
        elif tool_view is not None and tool_view["phase"] == "buy":
            summary = purchase_summary(tool_view)
        messages = [
            {"role": "system", "content": f"{BASE_PROMPT}\n{prompt}\n{JSON_INSTRUCTION}"},
            {"role": "user", "content": json.dumps(summary, separators=(",", ":"))},
        ]
        with open_client(settings) as client:
            report["step"] = "повтор без инструментов" if _retrying_tool_error else "запрос 1"
            log.info("%s · запрос к OpenRouter · %s / %s · ключ из %s",
                     context, report["model"], report["provider"], source)
            try:
                message = chat(client, messages, settings, tools, report)
            except EmptyCompletion:
                # Только для выбора из списка. Одиночная проверка покупки, вызов
                # инструмента и настройка резерва сохраняют прежний бюджет.
                if _retrying_tool_error or remaining < 2 or not summary.get("options"):
                    raise
                report["retried_empty"] = True
                report["step"] = "запрос 2 после пустого ответа"
                log.warning("%s · пустой ответ (finish_reason=stop) · повторяем один раз", context)
                messages[0]["content"] += '\nYour final answer must include the selected option number as "choice".'
                tools = []
                message = chat(client, messages, settings, tools, report)
            if message.get("tool_calls"):
                report["step"] = "вызов инструмента"
                names, results = tool_results(message["tool_calls"], tools, tool_view)
                # Оригинал сохраняет tool_calls и reasoning_details для продолжения.
                messages.append(message)
                messages.extend(results)
                report["tools_used"] = names
                report["step"] = "запрос 2 после " + ", ".join(names)
                log.info("%s · %s", context, report["step"])
                message = chat(client, messages, settings, tools, report)
                if message.get("tool_calls"):
                    raise ModelError("Модель повторно запросила инструмент вместо решения.")

        report["step"] = "проверка ответа"
        result = validate(_json_reply(message))
    except ModelError as error:
        # Groq can hallucinate an unadvertised `json` tool. In fast mode only,
        # try one plain JSON request if the first call was rejected and budget remains.
        if (not _retrying_tool_error and tool_view is not None and tool_view.get("extended_tools")
                and report["requests"] == 1 and remaining >= 2
                and str(error).startswith("HTTP 400") and "инструмент" in str(error)):
            log.warning("%s · провайдер отклонил инструменты · один повтор без tools",context)
            result = _ask(summary, context, report, requests_used+1,
                          prompt=prompt.removesuffix("\nUse tools only if needed, each at most once in a single batch. Then give the final JSON."),
                          validate=validate, tool_view=None, _retrying_tool_error=True)
            report["retried_tool_error"] = True
            report["ms"] = round((monotonic() - start) * 1000)
            return result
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
