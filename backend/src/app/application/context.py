"""Номер текущего запроса: доходит до сценариев и записей аудита (ADR-0020)."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

_REQUEST_ID: ContextVar[str | None] = ContextVar("request_id", default=None)
VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def current_request_id() -> str | None:
    return _REQUEST_ID.get()


def accepted_request_id(raw: str | None) -> str:
    """Номер из заголовка, если он похож на номер; иначе новый."""
    if raw is not None and VALID_REQUEST_ID.fullmatch(raw):
        return raw
    return str(uuid4())


@contextmanager
def request_scope(request_id: str) -> Iterator[str]:
    token = _REQUEST_ID.set(request_id)
    try:
        yield request_id
    finally:
        _REQUEST_ID.reset(token)
