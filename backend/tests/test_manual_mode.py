"""Согласованный MVP банковской фичи (расширенный режим выключен).

Спецификация: docs/features/bank-workplace/spec.md.

Все новые заявки идут специалисту, вероятность не показывается, исходы только «одобрить» и
«отказать», оформление и выдача не моделируются.
"""

from decimal import Decimal

import pytest
from browser import Browser
from world import World

from app.application.lifecycle import Acknowledgement, Moved, sign_contract
from app.application.results import Refused
from app.application.review import (
    OfficerDecision,
    OfficerOutcome,
    decide_application,
    take_application,
)
from app.domain.audit import AuditAction
from app.domain.credit import ApplicationStatus
from app.domain.dossier import UserRole
from app.domain.money import Money, TermMonths


@pytest.fixture
def world() -> World:
    return World(extended_process=False)


def test_clear_case_still_goes_to_specialist_without_probability(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    waiting = world.application(application.id)
    assert waiting.status is ApplicationStatus.MANUAL_REVIEW
    assert waiting.probability is None
    actions = [e.action for e in world.tables.audit if e.application_id == application.id]
    assert actions == [AuditAction.APPLICATION_SUBMITTED, AuditAction.SENT_TO_REVIEW]


def test_other_terms_are_not_offered(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    take_application(world.rt, officer, application.id)
    counter = OfficerDecision(
        outcome=OfficerOutcome.COUNTER,
        note="Меньше",
        amount=Money(amount=Decimal(500_000)),
        term=TermMonths(value=24),
    )
    assert isinstance(decide_application(world.rt, officer, application.id, counter), Refused)
    assert world.application(application.id).status is ApplicationStatus.MANUAL_REVIEW


def test_approval_ends_the_path_without_contract(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    take_application(world.rt, officer, application.id)
    approve = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
    assert isinstance(decide_application(world.rt, officer, application.id, approve), Moved)
    refused = sign_contract(world.rt, client, application.id, Acknowledgement(read_terms=True))
    assert isinstance(refused, Refused)
    assert world.application(application.id).status is ApplicationStatus.APPROVED


def test_client_sees_waiting_then_reason_without_percent_or_contract_link(world: World) -> None:
    browser = Browser(world)
    assert browser.register().status_code == 303
    user = world.tables.users[0]
    company = world.onboard(user)
    application = world.submit(user, company)
    page = browser.client.get(f"/applications/{application.id}").text
    assert "передаётся специалисту" in page
    world.decide_in_background()
    waiting = browser.client.get(f"/applications/{application.id}").text
    assert "вероятность" not in waiting
    assert "%" not in waiting.split("Условия кредита")[0].split("Что дальше")[0]
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    take_application(world.rt, officer, application.id)
    approve = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
    decide_application(world.rt, officer, application.id, approve)
    approved = browser.client.get(f"/applications/{application.id}").text
    assert "Одобрена" in approved
    assert "Условия подтверждены" in approved
    assert "Перейти к оформлению" not in approved
    assert "не моделируются" in approved
    assert browser.client.get(f"/applications/{application.id}/contract").status_code == 303
