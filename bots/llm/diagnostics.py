"""Диагностика OpenRouter. В браузер передаём только собственные сообщения."""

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
    """Ошибка, которую можно показать игроку."""

    def __init__(self, reason, *, category=None, retry_after=None):
        super().__init__(reason)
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
    400: "Проверь параметры модели и поддержку JSON Schema.",
    401: "Проверь OPENROUTER_API_KEY в .env и переменных окружения.",
    402: "Проверь баланс и лимит расходов ключа.",
    403: "Доступ запрещён. Проверь ограничения ключа и модели.",
    404: "Проверь OPENROUTER_URL, название модели и выбранного провайдера.",
    408: "Сервис не успел обработать запрос.",
    429: "Превышен лимит запросов. Подожди перед повтором.",
    502: "Провайдер вернул ошибку. Попробуй другую модель.",
    503: "Сервис недоступен. Проверь доступность модели и фильтр провайдера.",
}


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
    hint = HINTS.get(code, "Ошибка OpenRouter.")
    category = "temporary" if code in (502, 503, 504) else None
    delay = 3 if code == 429 and not retry else None
    if retry and re.fullmatch(r"[0-9]{1,8}", retry):
        hint += f" Повтори запрос через {retry} с."
        if code == 429 and int(retry) <= 15:
            delay = int(retry)
    return ModelError(f"{label}. {hint}", category=category, retry_after=delay)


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
        )
    if isinstance(cause, ssl.SSLError):
        return ModelError("Ошибка TLS при подключении к OpenRouter.")
    if isinstance(cause, socket.gaierror):
        return ModelError("DNS не нашёл сервер. Проверь OPENROUTER_URL и подключение к сети.")
    if isinstance(cause, ConnectionRefusedError):
        return ModelError("Сервер отклонил соединение. Проверь адрес и настройки прокси.")
    if isinstance(cause, ConnectionResetError):
        return ModelError(f"Соединение прервано ({type(cause).__name__}).")
    return ModelError(f"Сетевая ошибка ({type(cause).__name__}).")
