"""Журнал JSON с номером запроса, маскированием и кольцевым буфером (ADR-0020)."""

import json
import logging
import re
import threading
from collections import deque
from datetime import UTC, datetime

from app.application.context import current_request_id

BUFFER_SIZE = 2000
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"\+?\d[\d\s()-]{8,}\d")
INN = re.compile(r"(?<!\d)\d{10,12}(?!\d)")
MASK = "***"
EXTRA_FIELDS = ("method", "route", "status", "duration_ms")


def mask(text: str) -> str:
    """Почта, телефоны и 10–12 цифр (ИНН) не попадают в журнал."""
    return INN.sub(MASK, PHONE.sub(MASK, EMAIL.sub(MASK, text)))


class RequestIdFilter(logging.Filter):
    """Добавляет к каждой записи номер текущего запроса."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "request_id", None) is None:
            record.request_id = current_request_id()
        return True


def entry_of(record: logging.LogRecord) -> dict[str, object]:
    message = mask(record.getMessage())
    if record.exc_info:
        message = f"{message}\n{mask(logging.Formatter().formatException(record.exc_info))}"
    entry: dict[str, object] = {
        "at": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
        "level": record.levelname,
        "logger": record.name,
        "message": message,
        "request_id": getattr(record, "request_id", None),
    }
    for name in EXTRA_FIELDS:
        value = getattr(record, name, None)
        if value is not None:
            entry[name] = value
    return entry


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(entry_of(record), ensure_ascii=False)


class RingBufferHandler(logging.Handler):
    """Последние записи журнала в памяти процесса: для страницы системы и поиска по номеру."""

    def __init__(self, size: int = BUFFER_SIZE) -> None:
        super().__init__()
        self._entries: deque[dict[str, object]] = deque(maxlen=size)
        self._guard = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        entry = entry_of(record)
        with self._guard:
            self._entries.append(entry)

    def entries(self) -> tuple[dict[str, object], ...]:
        with self._guard:
            return tuple(self._entries)

    def by_request(self, request_id: str) -> tuple[dict[str, object], ...]:
        return tuple(e for e in self.entries() if e.get("request_id") == request_id)

    def problems(self, limit: int) -> tuple[dict[str, object], ...]:
        """Последние предупреждения и ошибки, новые сверху."""
        found = [e for e in self.entries() if e["level"] in {"WARNING", "ERROR", "CRITICAL"}]
        return tuple(reversed(found))[:limit]


BUFFER = RingBufferHandler()
_configured = False


def configure_logging() -> RingBufferHandler:
    """Журнал сервера: JSON в stdout, номер запроса, буфер в памяти. Повторный вызов безвреден."""
    global _configured  # noqa: PLW0603 — настройка журнала процесса выполняется один раз
    if not _configured:
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        stream = logging.StreamHandler()
        stream.setFormatter(JsonFormatter())
        for handler in (stream, BUFFER):
            handler.addFilter(RequestIdFilter())
            root.addHandler(handler)
        logging.getLogger("uvicorn.access").disabled = True
        _configured = True
    return BUFFER
