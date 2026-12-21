"""Диагностика OpenRouter. В браузер передаём только собственные сообщения."""
import json
import logging
import re
import socket
import ssl
from http.client import HTTPException
from urllib.error import URLError


log = logging.getLogger("monopoly.llm")
if not log.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [LLM] %(levelname)s %(message)s", "%H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


class ModelError(Exception):
    """Безопасное пояснение игроку и отдельная деталь для терминала."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.detail = detail


def safe_text(value, key):
    """Не печатаем заголовки, многострочный текст или ключи из сообщений сервиса."""
    if not isinstance(value, str):
        return ""
    if key:
        value = value.replace(key, "***")
    value = re.sub(r"(?i)\b(?:bearer\s+|sk-)[^\s,]+", "***", value)
    value = " ".join(value.split())
    return "".join(c for c in value if c.isprintable())[:300]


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
    if "json" in reason and "messages" in reason and "word" in reason:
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
    return hint, detail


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
    if code == 400 or status == 400:
        hint, detail = _bad_request(error)
    if retry and re.fullmatch(r"[0-9]{1,8}", retry):
        hint += f" Повтори запрос через {retry} с."
    return ModelError(f"{label}. {hint}", detail)


def http_error(error):
    # Не выводим HTML прокси, заголовки, metadata.raw или исходный запрос.
    try:
        body = json.loads(error.read(65536))
    except (OSError, HTTPException, ValueError):
        body = {}
    finally:
        error.close()
    problem = body.get("error", body) if isinstance(body, dict) else {}
    return api_error(problem, error.code, (error.headers or {}).get("Retry-After"))


def network_error(error, timeout):
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, TimeoutError) or str(cause).lower() == "timed out":
        return ModelError(f"Тайм-аут {timeout} с. Можно увеличить OPENROUTER_TIMEOUT в .env.")
    if isinstance(cause, ssl.SSLCertVerificationError):
        return ModelError("Не удалось проверить сертификат TLS. Проверь дату и сертификаты Python.",
                          getattr(cause, "verify_message", ""))
    if isinstance(cause, ssl.SSLError):
        return ModelError("Ошибка TLS при подключении к OpenRouter.", getattr(cause, "reason", ""))
    if isinstance(cause, socket.gaierror):
        return ModelError("DNS не нашёл сервер. Проверь OPENROUTER_URL и подключение к сети.")
    if isinstance(cause, ConnectionRefusedError):
        return ModelError("Сервер отклонил соединение. Проверь адрес и настройки прокси.")
    if isinstance(cause, (ConnectionResetError, HTTPException)):
        return ModelError(f"Соединение прервано ({type(cause).__name__}).")
    detail = cause if isinstance(cause, str) else getattr(cause, "strerror", "")
    return ModelError(f"Сетевая ошибка ({type(error).__name__}).", detail)
