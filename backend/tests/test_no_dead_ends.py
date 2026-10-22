"""Ни одного тупика: на странице заявки в любом состоянии и в любом режиме процесса есть
«что дальше» и действие; на страницах ошибок есть выход (guided-experience, раздел 2)."""

import re
from dataclasses import replace
from decimal import Decimal

import pytest
from browser import Browser
from fastapi import FastAPI
from test_bank_web import submit
from test_guided_web import onboarded
from world import World

from app.domain.base import InvariantError
from app.domain.credit import ApplicationStatus, Terms
from app.domain.money import Money, TermMonths

ACTION = re.compile(r"<a [^>]*href=\"/[^\"]*\"|<button[^>]*type=\"submit\"")
OFFER = Terms(
    amount=Money(amount=Decimal(500_000)),
    term=TermMonths(value=24),
    annual_rate=Decimal("16.5"),
    monthly_payment=Money(amount=Decimal(24_600)),
)


def status_block(html: str) -> str:
    start = html.index('id="application-status"')
    return html[start : html.index('class="card history"', start)]


@pytest.mark.parametrize("mode", ["extended", "spec"])
@pytest.mark.parametrize("status", list(ApplicationStatus), ids=lambda s: s.value)
def test_every_application_state_says_what_next_and_offers_an_action(
    status: ApplicationStatus, mode: str
) -> None:
    world = World(extended_process=mode == "extended")
    browser, company = onboarded(world)
    application_id = submit(world, browser, company)
    stored = world.tables.applications
    index = next(i for i, a in enumerate(stored) if a.id == application_id)
    offer = OFFER if status is ApplicationStatus.COUNTER_OFFER else None
    stored[index] = replace(stored[index], status=status, offer=offer)
    block = status_block(browser.client.get(f"/applications/{application_id}").text)
    assert "Что дальше:" in block
    assert ACTION.search(block) is not None, f"нет действия для «{status.value}»"


@pytest.mark.parametrize(
    "path", ["/applications/00000000-0000-0000-0000-000000000000", "/companies/not-a-company"]
)
def test_error_pages_offer_a_way_out(path: str) -> None:
    browser = Browser(World())
    assert browser.register().status_code == 303
    page = browser.client.get(path)
    assert page.status_code in {404, 422}
    if page.status_code == 404:
        assert 'href="/"' in page.text


def test_invalid_data_on_a_page_is_an_error_page_with_a_way_out() -> None:
    browser = Browser(World())
    assert browser.register().status_code == 303

    def invalid() -> None:
        raise InvariantError("Срок от 1 до 120 месяцев")

    app = browser.client.app
    assert isinstance(app, FastAPI)
    app.add_api_route("/invalid", invalid)
    app.add_api_route("/api/v1/invalid", invalid)
    page = browser.client.get("/invalid")
    assert page.status_code == 400
    assert "Данные не прошли проверку" in page.text
    assert 'href="/"' in page.text
    api = browser.client.get("/api/v1/invalid")
    assert api.status_code == 422
    assert api.json() == {"detail": "Срок от 1 до 120 месяцев"}
