"""Реальный источник сведений о компании: публичный поиск ФНС по ЕГРЮЛ/ЕГРИП (ADR-0027).

Включается настройкой `REGISTRY_SOURCE=fns`, по умолчанию система работает на моках. Публичный
поиск отдаёт название, регион, дату регистрации и руководителя; ОКВЭД в нём нет.
"""

import logging
import time
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Final

import httpx

from app.domain.facts import STATUS_ACTIVE, STATUS_LIQUIDATED
from app.domain.identity import Inn
from app.ports.services import (
    RegistryFound,
    RegistryNotFound,
    RegistryRecord,
    RegistryReply,
    SourceUnavailableError,
)

FNS_URL: Final = "https://egrul.nalog.ru"
RESULT_ATTEMPTS: Final = 3
PAUSE_SECONDS: Final = 0.7
SERVER_ERROR_FROM: Final = 500
MAX_BODY_BYTES: Final = 1024 * 1024
DATE_FORMAT: Final = "%d.%m.%Y"
ENTREPRENEUR_PREFIX: Final = "ИНДИВИДУАЛЬНЫЙ ПРЕДПРИНИМАТЕЛЬ "
CITY_PREFIXES: Final = ("Г.", "г.")
logger = logging.getLogger(__name__)


def _unavailable(message: str) -> SourceUnavailableError:
    logger.warning("ФНС: %s", message)
    return SourceUnavailableError()


def _json(response: httpx.Response) -> Mapping[str, object]:
    if response.status_code >= SERVER_ERROR_FROM or not response.is_success:
        raise _unavailable(f"код ответа {response.status_code}")
    if len(response.content) > MAX_BODY_BYTES:
        raise _unavailable("слишком большой ответ")
    try:
        data = response.json()
    except ValueError as error:
        raise _unavailable("ответ не JSON") from error
    if not isinstance(data, dict):
        raise _unavailable("неожиданная форма ответа")
    return data


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def _head_name(row: Mapping[str, object]) -> str:
    head = _text(row, "g")
    if head:
        return head.rpartition(": ")[2]
    name = _text(row, "n")
    if name.startswith(ENTREPRENEUR_PREFIX):
        return name.removeprefix(ENTREPRENEUR_PREFIX).title()
    return ""


def _city(row: Mapping[str, object]) -> str:
    region = _text(row, "rn")
    for prefix in CITY_PREFIXES:
        region = region.removeprefix(prefix)
    return region.strip()


def _registered(row: Mapping[str, object]) -> date:
    try:
        return datetime.strptime(_text(row, "r"), DATE_FORMAT).date()  # noqa: DTZ007 — только дата
    except ValueError as error:
        raise _unavailable("нет даты регистрации") from error


def parse_row(row: Mapping[str, object]) -> RegistryRecord:
    name = _text(row, "c") or _text(row, "n")
    if not name:
        raise _unavailable("нет названия")
    return RegistryRecord(
        legal_name=name,
        status=STATUS_LIQUIDATED if _text(row, "e") else STATUS_ACTIVE,
        registration_date=_registered(row),
        main_okved="",
        city=_city(row),
        head_name=_head_name(row),
    )


class FnsRegistrySource:
    def __init__(
        self,
        client: httpx.Client,
        base_url: str = FNS_URL,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._pause = pause

    def fetch(self, inn: Inn) -> RegistryReply:
        token = self._search(inn)
        rows, raw = self._result(token)
        row = next((item for item in rows if _text(item, "i") == inn.value), None)
        if row is None:
            return RegistryNotFound(raw=raw)
        return RegistryFound(record=parse_row(row), raw=raw)

    def _search(self, inn: Inn) -> str:
        try:
            response = self._client.post(f"{self._base_url}/", data={"query": inn.value})
        except httpx.HTTPError as error:
            raise _unavailable(type(error).__name__) from error
        payload = _json(response)
        token = payload.get("t")
        if payload.get("captchaRequired") or not isinstance(token, str) or not token:
            raise _unavailable("поиск не вернул ключ результата")
        return token

    def _result(self, token: str) -> tuple[list[Mapping[str, object]], str]:
        for attempt in range(RESULT_ATTEMPTS):
            try:
                response = self._client.get(f"{self._base_url}/search-result/{token}")
            except httpx.HTTPError as error:
                raise _unavailable(type(error).__name__) from error
            payload = _json(response)
            rows = payload.get("rows")
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)], response.text
            if attempt + 1 < RESULT_ATTEMPTS:
                self._pause(PAUSE_SECONDS)
        raise _unavailable("результат не подготовлен")
