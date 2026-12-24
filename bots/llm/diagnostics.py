"""Диагностика OpenRouter. В браузер передаём только собственные сообщения."""

import json
import logging
import re
import socket
import ssl


log = logging.getLogger("monopoly.llm")
if not log.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s [LLM] %(levelname)s %(message)s", "%H:%M:%S")
    )
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


class ModelError(Exception):
    """Безопасное пояснение игроку и отдельная деталь для терминала."""

    def __init__(self, reason, detail="", *, category=None, retry_after=None):
        super().__init__(reason)
        self.detail = detail
        self.category = category
        self.retry_after = retry_after


def safe_text(value, key=""):
    """Редактируем секрет из диагностической строки, ограничиваем её длину."""
    if not isinstance(value, str):
        return ""
    text = value
    if key:
        text = text.replace(str(key), "[REDACTED]")
    text = re.sub(r"(?i)bearer\s+[^\s,;]+", "Bearer [REDACTED]", text)
    text = re.sub(r"\b(?:sk-or-v1-|sk-|gsk_)[a-zA-Z0-9_-]+", "[REDACTED]", text)
    return text.replace("\r", " ").replace("\n", " ")[:500]


HINTS = {
    400: "Запрос отклонён. Подробности в терминале сервера.",
    401: "Проверь OPENROUTER_API_KEY в .env и переменных окружения.",
    402: "Проверь баланс и лимит расходов ключа.",
    403: "Доступ запрещён. Проверь ограничения ключа и модели.",
    404: "Проверь OPENROUTER_URL, название модели и выбранного провайдера.",
    408: "Сервис не успел обработать запрос.",
    429: "Превышен лимит запросов. Подожди перед повтором.",
    502: "Провайдер вернул ошибку. Попробуй другую модель.",
    503: "Сервис недоступен. Проверь доступность модели и фильтр провайдера.",
}


def _bad_request(error):
    """Из ответа провайдера берём только причину, без запроса и failed_generation."""
    metadata = error.get("metadata")
    raw = metadata.get("raw") if isinstance(metadata, dict) else None
    raw_text = ""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            # Свободный текст используем только для распознавания причины.
            raw_text, raw = raw, None
    problem = raw.get("error", raw) if isinstance(raw, dict) else None
    if not isinstance(problem, dict):
        problem = error
    message = problem.get("message") or error.get("message")
    detail = message if isinstance(message, str) else ""
    fields = [problem.get("code"), problem.get("param")]
    tags = [s for s in fields if isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,60}", s)]
    if tags:
        detail = " · ".join([*tags, detail])

    # В игру отправляем только собственные пояснения. Текст сервиса остаётся
    # в терминале после обработки safe_text.
    reason = (detail + " " + raw_text).lower()
    category = None
    if (
        "tool_use_failed" in reason
        or "tool call" in reason
        or "tool_call" in reason
        or "tool_choice" in reason
        or "request.tools" in reason
        or "tools" in reason
    ):
        category = "tool_protocol"
        hint = "Провайдер отклонил параметры инструментов."
    elif "json" in reason and "messages" in reason and "word" in reason:
        hint = "Провайдер требует явно указать JSON в сообщениях."
    elif "json_validate_failed" in reason or "failed to generate json" in reason:
        hint = "Провайдер не смог получить от модели корректный JSON."
    elif "parsing failed" in reason or "generated output that could not be parsed" in reason:
        hint = "Провайдер не смог разобрать ответ модели. Команда не получена."
    elif "reasoning" in reason:
        hint = "Провайдер отклонил параметры reasoning. Проверь OPENROUTER_REASONING."
    elif "response_format" in reason:
        hint = "Провайдер отклонил формат ответа response_format."
    elif "tool_choice" in reason or "tools" in reason:
        hint = "Провайдер отклонил параметры инструментов."
    elif "max_tokens" in reason or "max_completion_tokens" in reason:
        hint = "Провайдер отклонил лимит токенов ответа."
    elif not detail or detail.lower() == "provider returned error":
        hint = "Запрос отклонён. OpenRouter не передал точную причину."
    else:
        hint = HINTS[400]
    if category is None and any(
        x in reason
        for x in (
            "response_format",
            "json_schema",
            "json_validate_failed",
            "failed to generate json",
            "parsing failed",
            "structured output",
        )
    ):
        category = "output_protocol"
    return hint, detail, category


def api_error(error, status=200, retry=None):
    """OpenRouter может сообщить об ошибке даже при HTTP 200."""
    if not isinstance(error, dict):
        error = {"message": error}
    code = error.get("code")
    if not isinstance(code, int):
        code = int(code) if isinstance(code, str) and re.fullmatch(r"[0-9]{3}", code) else status
    label = f"HTTP {status}"
    if code != status:
        label += f" · код API {code}"
    hint = HINTS.get(code, "Ошибка OpenRouter. Подробности в терминале сервера.")
    detail = error.get("message", "")
    category = None
    if code == 400 or status == 400:
        hint, detail, category = _bad_request(error)
    elif status in (200, 502, 503, 504) and code in (502, 503, 504):
        category = "temporary"
    delay = 3 if code == 429 and not retry else None
    if retry and re.fullmatch(r"[0-9]{1,8}", retry):
        hint += f" Повтори запрос через {retry} с."
        if code == 429 and int(retry) <= 15:
            delay = int(retry)
    return ModelError(f"{label}. {hint}", detail, category=category, retry_after=delay)


def provider_diagnostic(detail):
    """Only known provider markers. Free-form body may contain prompts, tokens or generated output."""
    lowered = str(detail).lower()
    markers = (
        "tool_use_failed",
        "tool_choice",
        "request.tools",
        "tool_calls",
        "response_format",
        "json_validate_failed",
        "parsing failed",
        "json_schema",
        "max_tokens",
        "reasoning",
        "messages.",
        "additionalproperties",
    )
    return ", ".join(tag for tag in markers if tag in lowered) or "нет безопасного кода"


def timeout_error(timeout):
    return ModelError(f"Тайм-аут {timeout} с. Можно увеличить OPENROUTER_TIMEOUT в .env.")


def network_error(error, timeout):
    # SDK и httpx оборачивают системные исключения. Из сообщений об ошибках
    # подключения не выводим адреса прокси, заголовки и прочие детали запроса.
    cause = error
    while cause.__cause__ is not None:
        cause = cause.__cause__
    if isinstance(cause, TimeoutError) or str(cause).lower() == "timed out":
        return timeout_error(timeout)
    if isinstance(cause, ssl.SSLCertVerificationError):
        return ModelError(
            "Не удалось проверить сертификат TLS. Проверь дату и сертификаты Python.",
            getattr(cause, "verify_message", ""),
        )
    if isinstance(cause, ssl.SSLError):
        return ModelError("Ошибка TLS при подключении к OpenRouter.", getattr(cause, "reason", ""))
    if isinstance(cause, socket.gaierror):
        return ModelError("DNS не нашёл сервер. Проверь OPENROUTER_URL и подключение к сети.")
    if isinstance(cause, ConnectionRefusedError):
        return ModelError("Сервер отклонил соединение. Проверь адрес и настройки прокси.")
    if isinstance(cause, ConnectionResetError):
        return ModelError(f"Соединение прервано ({type(cause).__name__}).")
    return ModelError(f"Сетевая ошибка ({type(cause).__name__}).")
