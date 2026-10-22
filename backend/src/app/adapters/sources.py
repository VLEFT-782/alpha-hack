import logging
from collections.abc import Mapping
from datetime import date
from typing import Final

import httpx

from app.domain.base import InvariantError
from app.domain.facts import HISTORY_NONE, HISTORY_PRESENT
from app.domain.identity import Inn
from app.domain.money import parse_money
from app.domain.system import FaultMode, Faults
from app.ports.services import (
    BureauFound,
    BureauNoHistory,
    BureauRecord,
    BureauReply,
    RegistryFound,
    RegistryNotFound,
    RegistryRecord,
    RegistryReply,
    SourceUnavailableError,
)

REQUEST_TIMEOUT_SECONDS: Final = 8.0
SERVER_ERROR_FROM: Final = 500
NOT_FOUND: Final = 404
logger = logging.getLogger(__name__)


def new_client(timeout_seconds: float = REQUEST_TIMEOUT_SECONDS) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds)


def _get(client: httpx.Client, url: str) -> httpx.Response:
    """Ответ источника; любой сбой связи или сервера означает «источник недоступен»."""
    try:
        response = client.get(url)
    except httpx.HTTPError as error:
        logger.warning("Источник не ответил: %s", type(error).__name__)
        raise SourceUnavailableError from error
    if response.status_code >= SERVER_ERROR_FROM:
        logger.warning("Источник вернул ошибку %s", response.status_code)
        raise SourceUnavailableError
    return response


def _payload(response: httpx.Response) -> Mapping[str, object]:
    try:
        data = response.json()
    except ValueError as error:
        raise SourceUnavailableError from error
    if not isinstance(data, dict):
        raise SourceUnavailableError
    return data


def _text(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if isinstance(value, str) and value:
        return value
    logger.warning("В ответе источника нет поля %s", key)
    raise SourceUnavailableError


def _number(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    logger.warning("В ответе источника нет числа %s", key)
    raise SourceUnavailableError


def parse_registry_payload(payload: Mapping[str, object]) -> RegistryRecord:
    try:
        registered = date.fromisoformat(_text(payload, "registration_date"))
    except ValueError as error:
        raise SourceUnavailableError from error
    return RegistryRecord(
        legal_name=_text(payload, "name"),
        status=_text(payload, "status"),
        registration_date=registered,
        main_okved=_text(payload, "okved"),
        city=_text(payload, "city"),
        head_name=_text(payload, "head_name"),
    )


def parse_bureau_payload(payload: Mapping[str, object]) -> BureauRecord:
    try:
        return BureauRecord(
            score=_number(payload, "score"),
            delinquencies_12m=_number(payload, "delinquencies_12m"),
            monthly_payments=parse_money(_text(payload, "monthly_payments")),
            debt_balance=parse_money(_text(payload, "debt_balance")),
        )
    except InvariantError as error:
        raise SourceUnavailableError from error


class HttpRegistrySource:
    def __init__(self, base_url: str, client: httpx.Client) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client

    def fetch(self, inn: Inn) -> RegistryReply:
        response = _get(self._client, f"{self._base_url}/registry/companies/{inn.value}")
        if response.status_code == NOT_FOUND:
            return RegistryNotFound(raw=response.text)
        if not response.is_success:
            raise SourceUnavailableError
        return RegistryFound(record=parse_registry_payload(_payload(response)), raw=response.text)


class HttpBureauSource:
    def __init__(self, base_url: str, client: httpx.Client) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client

    def fetch(self, inn: Inn) -> BureauReply:
        response = _get(self._client, f"{self._base_url}/bureau/reports/{inn.value}")
        if not response.is_success:
            raise SourceUnavailableError
        payload = _payload(response)
        history = payload.get("history")
        if history == HISTORY_NONE:
            return BureauNoHistory(raw=response.text)
        if history != HISTORY_PRESENT:
            raise SourceUnavailableError
        return BureauFound(record=parse_bureau_payload(payload), raw=response.text)


class HttpFaultControl:
    """Служебный адрес моков: режимы сбоев источников для показа (ADR-0020)."""

    def __init__(self, base_url: str, client: httpx.Client) -> None:
        self._url = f"{base_url.rstrip('/')}/control/faults"
        self._client = client

    def get(self) -> Faults:
        payload = _payload(_get(self._client, self._url))
        return Faults(
            registry=FaultMode(_text(payload, "registry")),
            bureau=FaultMode(_text(payload, "bureau")),
        )

    def set(self, faults: Faults) -> None:
        body = {"registry": faults.registry.value, "bureau": faults.bureau.value}
        try:
            response = self._client.put(self._url, json=body)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise SourceUnavailableError from error
