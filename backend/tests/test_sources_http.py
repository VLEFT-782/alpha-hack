"""Клиенты источников против смоделированных реестра и БКИ: один контракт с двух сторон."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.sources import HttpBureauSource, HttpRegistrySource
from app.domain.identity import parse_inn, with_checksum
from app.mocks.application import create_mocks_app
from app.mocks.scenarios import SCENARIOS, find_scenario
from app.ports.services import (
    BureauFound,
    BureauNoHistory,
    RegistryFound,
    RegistryNotFound,
    SourceUnavailableError,
)

BASE = "http://testserver"


def _scenario_inn(prefix: str) -> str:
    scenario = next(s for s in SCENARIOS if s.description.startswith(prefix))
    return scenario.inn


def _registry() -> HttpRegistrySource:
    return HttpRegistrySource(BASE, TestClient(create_mocks_app()))


def _bureau() -> HttpBureauSource:
    return HttpBureauSource(BASE, TestClient(create_mocks_app()))


def test_every_test_inn_is_valid() -> None:
    for scenario in SCENARIOS:
        assert parse_inn(scenario.inn).value == scenario.inn


def test_registry_returns_company_card() -> None:
    reply = _registry().fetch(parse_inn(_scenario_inn("Обычное ООО")))
    assert isinstance(reply, RegistryFound)
    assert reply.record.legal_name == 'ООО "Ромашка"'
    assert reply.record.head_name == "Иванова Анна Сергеевна"


def test_registry_reports_liquidated_status_as_data() -> None:
    reply = _registry().fetch(parse_inn(_scenario_inn("Ликвидированная")))
    assert isinstance(reply, RegistryFound)
    assert reply.record.status == "liquidated"


def test_unknown_inn_is_not_found_not_an_error() -> None:
    reply = _registry().fetch(parse_inn(with_checksum("123456780")))
    assert isinstance(reply, RegistryNotFound)


def test_failing_registry_is_unavailable() -> None:
    with pytest.raises(SourceUnavailableError):
        _registry().fetch(parse_inn(_scenario_inn("Реестр недоступен")))


def test_bureau_returns_good_report() -> None:
    reply = _bureau().fetch(parse_inn(_scenario_inn("Обычное ООО")))
    assert isinstance(reply, BureauFound)
    assert reply.record.score == 780
    assert reply.record.delinquencies_12m == 0


def test_bureau_returns_bad_report() -> None:
    reply = _bureau().fetch(parse_inn(_scenario_inn("Плохая")))
    assert isinstance(reply, BureauFound)
    assert reply.record.delinquencies_12m == 3


def test_missing_history_is_a_result() -> None:
    reply = _bureau().fetch(parse_inn(_scenario_inn("Молодая")))
    assert isinstance(reply, BureauNoHistory)


def test_failing_bureau_is_unavailable() -> None:
    with pytest.raises(SourceUnavailableError):
        _bureau().fetch(parse_inn(_scenario_inn("Реестр отвечает, БКИ")))


def test_scenario_lookup_ignores_unknown_inn() -> None:
    assert find_scenario(with_checksum("123456780")) is None


def _client(handler: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=handler)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="не json"),
        httpx.Response(200, json=["список"]),
        httpx.Response(200, json={"name": "ООО"}),
        httpx.Response(200, json={"name": "ООО", "registration_date": "вчера"}),
        httpx.Response(502),
    ],
)
def test_broken_registry_answer_means_unavailable(response: httpx.Response) -> None:
    transport = httpx.MockTransport(lambda _request: response)
    source = HttpRegistrySource(BASE, _client(transport))
    with pytest.raises(SourceUnavailableError):
        source.fetch(parse_inn(_scenario_inn("Обычное ООО")))


def test_timeout_means_unavailable() -> None:
    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("нет связи", request=request)

    source = HttpRegistrySource(BASE, _client(httpx.MockTransport(raise_timeout)))
    with pytest.raises(SourceUnavailableError):
        source.fetch(parse_inn(_scenario_inn("Обычное ООО")))


def test_unknown_bureau_history_value_means_unavailable() -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json={"history": "???"}))
    source = HttpBureauSource(BASE, _client(transport))
    with pytest.raises(SourceUnavailableError):
        source.fetch(parse_inn(_scenario_inn("Обычное ООО")))
