"""Необязательный реальный источник сведений о компании: ФНС (docs/features/fns-registry/spec.md,
REQ-FUN-012, REQ-QLT-015). Сеть в тестах не используется: ответы подменены."""

from datetime import date

import httpx
import pytest

from app.adapters.fns import FnsRegistrySource
from app.application.sources import registry_drafts
from app.domain.base import InvariantError
from app.domain.facts import FactCode
from app.domain.identity import parse_inn, with_checksum
from app.ports.services import RegistryFound, RegistryNotFound, SourceUnavailableError
from app.settings import parse_registry_source

INN = parse_inn(with_checksum("770708389"))
ROW = {
    "c": "ПАО СБЕРБАНК",
    "g": "ПРЕЗИДЕНТ, ПРЕДСЕДАТЕЛЬ ПРАВЛЕНИЯ: Греф Герман Оскарович",
    "i": INN.value,
    "k": "ul",
    "n": 'ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО "СБЕРБАНК РОССИИ"',
    "r": "16.08.2002",
    "rn": "Г.Москва",
}


def source(
    rows: list[dict[str, str]] | None = None,
    *,
    search: dict[str, object] | None = None,
    results: list[httpx.Response] | None = None,
    pauses: list[float] | None = None,
) -> FnsRegistrySource:
    queue = list(results or [httpx.Response(200, json={"rows": rows or []})])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json=search or {"t": "token", "captchaRequired": False})
        assert request.url.path == "/search-result/token"
        return queue.pop(0) if len(queue) > 1 else queue[0]

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return FnsRegistrySource(
        client, pause=(pauses.append if pauses is not None else lambda _: None)
    )


def test_found_company_becomes_a_registry_record() -> None:
    reply = source([ROW]).fetch(INN)

    assert isinstance(reply, RegistryFound)
    record = reply.record
    assert record.legal_name == "ПАО СБЕРБАНК"
    assert record.head_name == "Греф Герман Оскарович"
    assert record.registration_date == date(2002, 8, 16)
    assert record.city == "Москва"
    assert record.status == "active"
    assert record.main_okved == ""


def test_company_with_end_date_is_liquidated() -> None:
    reply = source([{**ROW, "e": "01.01.2024"}]).fetch(INN)
    assert isinstance(reply, RegistryFound)
    assert reply.record.status == "liquidated"


def test_entrepreneur_is_his_own_head() -> None:
    row = {
        "i": INN.value,
        "k": "fl",
        "n": "ИНДИВИДУАЛЬНЫЙ ПРЕДПРИНИМАТЕЛЬ ИВАНОВ ИВАН ИВАНОВИЧ",
        "r": "07.07.2021",
        "rn": "Респ. Татарстан",
    }
    reply = source([row]).fetch(INN)
    assert isinstance(reply, RegistryFound)
    assert reply.record.head_name == "Иванов Иван Иванович"
    assert reply.record.city == "Респ. Татарстан"


def test_empty_answer_means_not_found() -> None:
    assert isinstance(source([]).fetch(INN), RegistryNotFound)


def test_row_of_another_company_is_not_taken() -> None:
    assert isinstance(source([{**ROW, "i": "7700000000"}]).fetch(INN), RegistryNotFound)


def test_captcha_means_source_unavailable() -> None:
    with pytest.raises(SourceUnavailableError):
        source([ROW], search={"captchaRequired": True}).fetch(INN)


def test_search_without_token_means_source_unavailable() -> None:
    with pytest.raises(SourceUnavailableError):
        source([ROW], search={"captchaRequired": False}).fetch(INN)


def test_server_error_and_broken_body_mean_source_unavailable() -> None:
    for response in (httpx.Response(500), httpx.Response(200, text="не json")):
        with pytest.raises(SourceUnavailableError):
            source(results=[response]).fetch(INN)


def test_no_connection_means_source_unavailable() -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("нет связи")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    with pytest.raises(SourceUnavailableError):
        FnsRegistrySource(client, pause=lambda _: None).fetch(INN)


def test_result_that_is_still_preparing_is_asked_again() -> None:
    pauses: list[float] = []
    waiting = httpx.Response(200, json={"status": "wait"})
    done = httpx.Response(200, json={"rows": [ROW]})

    reply = source(results=[waiting, waiting, done], pauses=pauses).fetch(INN)

    assert isinstance(reply, RegistryFound)
    assert len(pauses) == 2


def test_result_that_never_gets_ready_is_unavailable() -> None:
    waiting = httpx.Response(200, json={"status": "wait"})
    with pytest.raises(SourceUnavailableError):
        source(results=[waiting]).fetch(INN)


def test_missing_okved_creates_no_okved_fact() -> None:
    reply = source([ROW]).fetch(INN)
    assert isinstance(reply, RegistryFound)
    codes = {draft.code for draft in registry_drafts(reply.record)}
    assert FactCode.MAIN_OKVED not in codes
    assert FactCode.LEGAL_NAME in codes
    assert FactCode.REGISTRY_HEAD_NAME in codes


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, "mock"), ("", "mock"), ("mock", "mock"), (" FNS ", "fns")]
)
def test_registry_source_setting(raw: str | None, expected: str) -> None:
    assert parse_registry_source(raw) == expected


def test_unknown_registry_source_is_rejected() -> None:
    with pytest.raises(InvariantError, match="REGISTRY_SOURCE"):
        parse_registry_source("real")
