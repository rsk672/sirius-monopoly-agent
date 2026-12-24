"""Запросы к OpenRouter через официальный Python SDK OpenAI."""

import json
import sys
from contextlib import contextmanager

from bots.llm.diagnostics import ModelError, api_error, log, network_error, safe_text, timeout_error


class EmptyCompletion(ModelError):
    """Провайдер сообщил stop, но не прислал ни команды, ни вызова инструмента."""


@contextmanager
def open_client(settings):
    """Один клиент на решение, включая повтор или вызов инструментов."""
    # Обычные боты и игра без ключа работают и без установленного SDK.
    try:
        from httpx import URL, InvalidURL
        from openai import (
            APIConnectionError,
            APIStatusError,
            APITimeoutError,
            DefaultHttpxClient,
            OpenAI,
            OpenAIError,
        )
    except ImportError as error:
        package = error.name if error.name in ("openai", "httpx") else "openai или httpx"
        raise ModelError(
            f"Не удалось импортировать {package}. Проверь зависимости из requirements.txt.",
            f"Python {sys.executable} · {type(error).__name__}",
        ) from error

    # Поддерживаем и старый полный адрес из .env. SDK сам добавляет путь метода.
    base_url = settings["OPENROUTER_URL"].rstrip("/").removesuffix("/chat/completions")
    try:
        url = URL(base_url)
    except InvalidURL as error:
        raise ModelError("Некорректный адрес OPENROUTER_URL.") from error
    if (
        url.scheme != "https"
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
        or (url.port is not None and not 1 <= url.port <= 65535)
    ):
        raise ModelError("В OPENROUTER_URL нужен полный HTTPS-адрес API.")
    raw = settings["OPENROUTER_TIMEOUT"]
    if not raw.isdecimal() or len(raw) > 3 or not 1 <= int(raw) <= 120:
        raise ModelError("OPENROUTER_TIMEOUT должен быть целым числом от 1 до 120 секунд.")
    timeout = int(raw)
    try:
        with OpenAI(
            api_key=settings["OPENROUTER_API_KEY"],
            base_url=base_url,
            timeout=timeout,
            max_retries=0,  # Повторы учитывает агент в лимите на партию.
            http_client=DefaultHttpxClient(follow_redirects=False),
        ) as client:
            yield client
    except APIStatusError as error:
        # Не показываем игроку исходный ответ сервера и содержимое запроса.
        problem = error.body if isinstance(error.body, dict) else {}
        raise api_error(
            problem, error.status_code, error.response.headers.get("retry-after")
        ) from error
    except APITimeoutError as error:
        raise timeout_error(timeout) from error
    except APIConnectionError as error:
        raise network_error(error, timeout) from error
    except OpenAIError as error:
        raise ModelError(f"Ошибка SDK OpenAI ({type(error).__name__}).") from error
    except json.JSONDecodeError as error:
        raise ModelError("Сервер вернул не JSON. Проверь OPENROUTER_URL и прокси.") from error


def groq_structured(settings):
    return settings["OPENROUTER_PROVIDER"].lower() == "groq" and settings["OPENROUTER_MODEL"] in (
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
    )


def supports_schema(settings):
    if settings.get("COMPACT_POLICY"):
        return True
    model = settings["OPENROUTER_MODEL"]
    if model == "google/gemma-4-26b-a4b-it" and settings["OPENROUTER_PROVIDER"].lower() == "darkbloom/int4":
        return True
    deepinfra = settings["OPENROUTER_PROVIDER"].lower() == "deepinfra/bf16"
    return (groq_structured(settings) or model == "mistralai/mistral-5-nano"
            or (deepinfra and model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b")))


def explain(settings):
    return (settings.get("LLM_LOG_DIR", "").lower() != "off"
            and settings.get("LLM_EXPLAIN", "true").lower() in ("1", "true", "yes"))


def _provider_info(choice, entry, secret):
    """Записываем только опубликованную сводку. Сырые и подписанные блоки не копируем."""
    finish = getattr(choice, "finish_reason", None)
    if finish in ("stop", "length", "tool_calls", "content_filter", "error"):
        entry["finish"] = finish
    details = getattr(choice.message, "reasoning_details", None)
    if not isinstance(details, list):
        return
    for item in details:
        if isinstance(item, dict) and item.get("type") == "reasoning.summary":
            summary = safe_text(item.get("summary"), secret)
            if summary:
                entry["provider_summary"] = summary
                return


def chat(client, messages, settings, tools, report, *, response_schema=None, plain=False):
    model = settings["OPENROUTER_MODEL"]
    provider = settings["OPENROUTER_PROVIDER"]
    groq_oss = groq_structured(settings)
    reasoning = groq_oss or settings["OPENROUTER_REASONING"].lower() in ("1", "true", "yes")
    raw = settings["OPENROUTER_MAX_TOKENS"]
    if raw and (not raw.isdecimal() or len(raw) > 6 or int(raw) == 0):
        raise ModelError("OPENROUTER_MAX_TOKENS должен быть целым числом от 1 до 999999.")
    # У Nano рассуждения могут занять весь короткий ответ даже без параметра reasoning.
    needs_room = reasoning or model == "mistralai/mistral-5-nano"
    max_tokens = int(raw) if raw else (2048 if needs_room else 128)

    # Дополнительные параметры маршрутизации и рассуждений OpenRouter.
    extra = {}
    if provider:
        extra["provider"] = {"only": [provider], "allow_fallbacks": False}
    effort = "off"
    if settings.get("COMPACT_POLICY") and model == "deepseek/deepseek-v4.1-flash-1214":
        if provider == "primalabs/mxfp4":
            # Не переходить на более дорогой тариф при изменении цены.
            extra["provider"]["max_price"] = {"prompt": 0.034, "completion": 0.16}
        extra["reasoning"] = {"effort": "none", "exclude": True}
    elif reasoning:
        effort = settings.get("OPENROUTER_REASONING_EFFORT", "low").lower()
        if effort not in ("low", "medium", "high"):
            raise ModelError("OPENROUTER_REASONING_EFFORT допускает low, medium или high.")
        extra["reasoning"] = {"effort": effort, "exclude": not explain(settings)}

    options = {}
    if not tools and not plain and supports_schema(settings) and response_schema is not None:
        options["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "game_decision", "strict": True, "schema": response_schema},
        }
    elif not tools and not plain and not groq_oss:
        options["response_format"] = {"type": "json_object"}
    if tools:
        options["tools"] = tools
        options["tool_choice"] = "none" if report.get("final_only") else "auto"
    report["params"] = (
        f"response_format={options.get('response_format', {}).get('type', 'off')} "
        f"reasoning={effort} tools={bool(tools)} max_tokens={max_tokens}"
    )
    report["requests"] += 1
    entry = dict(request=report["requests"], tools_enabled=bool(tools), effort=effort,
                 format=options.get("response_format", {}).get("type", "text"),
                 provider_summary=None)
    report.setdefault("calls", []).append(entry)
    # Translate individual HTTP failures here so a bounded repair does not close the client.
    from openai import APIStatusError

    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            extra_body=extra,
            **options,
        )
    except APIStatusError as error:
        problem = error.body if isinstance(error.body, dict) else {}
        raise api_error(
            problem, error.status_code, error.response.headers.get("retry-after")
        ) from error
    if not hasattr(response, "choices"):
        raise ModelError("Сервер вернул не JSON. Проверь OPENROUTER_URL и прокси.")
    _record_usage(response.usage, report)
    for key in ("prompt_tokens", "completion_tokens", "cost"):
        value = getattr(response.usage, key, None)
        if type(value) in (int, float):
            entry[key] = value
    if getattr(response, "error", None):
        raise api_error(response.error)
    if (
        not isinstance(response.choices, list)
        or not response.choices
        or not hasattr(response.choices[0], "message")
    ):
        raise ModelError("В ответе OpenRouter отсутствует choices[0].")
    choice = response.choices[0]
    if explain(settings):
        _provider_info(choice, entry, settings["OPENROUTER_API_KEY"])
    if getattr(choice, "error", None):
        raise api_error(choice.error)

    for field in ("model", "provider"):
        value = getattr(response, field, None)
        if isinstance(value, str):
            report[field] = safe_text(value, settings["OPENROUTER_API_KEY"])
    return _message(choice, max_tokens, report)


def _record_usage(usage, report):
    if not hasattr(usage, "total_tokens"):
        return
    for field in ("prompt_tokens", "completion_tokens", "cost"):
        value = getattr(usage, field, None)
        if isinstance(value, (int, float)):
            report[field] = report.get(field, 0) + value
    internal = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None)
    if type(internal) is int:
        report["reasoning_tokens"] = report.get("reasoning_tokens", 0) + internal
    if type(usage.total_tokens) is int:
        report["tokens"] = report.get("tokens", 0) + usage.total_tokens
        log.info(
            "OpenRouter · %s · токенов %d%s",
            report["step"],
            usage.total_tokens,
            f" · из них на рассуждения {internal}" if type(internal) is int else "",
        )


def _message(choice, max_tokens, report):
    finish = choice.finish_reason
    if finish == "content_filter":
        raise ModelError("Ответ заблокирован фильтром провайдера.")
    message = choice.message
    if finish == "length":
        # На границе лимита проверяем даже короткий ответ, если команда успела прийти.
        report["token_limit"] = max_tokens
        if getattr(message, "tool_calls", None) or not getattr(message, "content", None):
            # Если остался запрос в бюджете решения, agent.decide запросит только команду.
            raise ModelError(
                f"Модель исчерпала OPENROUTER_MAX_TOKENS={max_tokens} до выдачи команды.",
                category="answer",
            )
    if not hasattr(message, "model_dump"):
        raise ModelError("Нет объекта choices[0].message в ответе OpenRouter.")
    if message.refusal:
        raise ModelError("Модель отказалась выполнить запрос.")

    # Сохраняем также нестандартные поля OpenRouter для продолжения после инструмента.
    result = message.model_dump(exclude_unset=True, warnings=False)
    result.pop("refusal", None)
    content = result.get("content")
    if isinstance(content, list) and all(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        for part in content
    ):
        content = "".join(part["text"] for part in content)
        result["content"] = content
    empty = content is None or (isinstance(content, str) and not content.strip())
    if empty and not message.tool_calls:
        detail = f"finish_reason={finish}" if isinstance(finish, str) else ""
        error = EmptyCompletion if finish == "stop" else ModelError
        raise error("Пустой ответ модели (message.content).", detail)
    return result
