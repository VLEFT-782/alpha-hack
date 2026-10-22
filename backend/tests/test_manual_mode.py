"""Согласованный MVP банковской фичи (расширенный режим выключен).

Спецификация: docs/features/bank-workplace/spec.md.

Все новые заявки идут специалисту, вероятность не показывается, исходы только «одобрить» и
«отказать», оформление и выдача не моделируются.
"""

from decimal import Decimal
from uuid import UUID

import pytest
from browser import Browser
from world import World

from app.application.lifecycle import Acknowledgement, Moved, sign_contract, withdraw_application
from app.application.results import Forbidden, Refused
from app.application.review import (
    OfficerDecision,
    OfficerOutcome,
    decide_application,
    recent_audit,
    take_application,
)
from app.application.support import NewTicket, open_ticket
from app.domain.audit import AuditAction
from app.domain.base import InvariantError
from app.domain.credit import ApplicationStatus
from app.domain.dossier import User, UserRole
from app.domain.money import Money, TermMonths
from app.domain.support import TicketTopic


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


def _approved(world: World) -> tuple[World, User, tuple[UUID, UUID]]:
    client = world.register()
    company_id = world.onboard(client)
    application = world.submit(client, company_id)
    world.decide_in_background()
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    take_application(world.rt, officer, application.id)
    approve = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
    assert isinstance(decide_application(world.rt, officer, application.id, approve), Moved)
    return world, client, (company_id, application.id)


def test_approval_is_final_so_it_cannot_be_withdrawn(world: World) -> None:
    _world, client, (_company, application_id) = _approved(world)
    refused = withdraw_application(world.rt, client, application_id)
    assert isinstance(refused, Refused)
    assert world.application(application_id).status is ApplicationStatus.APPROVED


def test_company_can_apply_again_after_approval(world: World) -> None:
    _world, client, (company_id, _application_id) = _approved(world)
    second = world.submit(client, company_id)
    assert second.status is ApplicationStatus.IN_PROCESSING


def test_officer_cannot_approve_without_a_reason(world: World) -> None:
    with pytest.raises(InvariantError):
        OfficerDecision(outcome=OfficerOutcome.APPROVE, note="  ")


def test_audit_page_is_not_pushed_out_by_other_roles_events(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    for number in range(30):
        open_ticket(
            world.rt,
            client,
            NewTicket(topic=TicketTopic.QUESTION, subject=f"Вопрос {number}", text="Текст"),
        )
    lines = recent_audit(world.rt, officer, 10)
    assert not isinstance(lines, Forbidden)
    assert any(line.event.application_id == application.id for line in lines)
