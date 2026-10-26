"""REQ-FUN-005, REQ-FUN-017: черновик соответствует доступному пути после одобрения.

В PROCESS_EXTENDED=0 одобрение — итог; договор и выдача доступны только в расширенном режиме.
Проверки HTTP используют TestClient, без запуска браузера.
"""

from html import unescape
from uuid import UUID

import pytest
from browser import Browser
from test_support_draft import SUPPORT, approved_phrase, draft_of, taken
from world import World

from app.application.lifecycle import Moved
from app.application.review import (
    OfficerDecision,
    OfficerOutcome,
    decide_application,
    take_application,
)
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import User, UserRole
from app.logic.formatting import format_money


def approved_ticket(*, extended: bool) -> tuple[World, User, UUID, Application]:
    world = World(extended_process=extended)
    client = world.register()
    case = world.submit(client, world.onboard(client))
    world.decide_in_background()
    if not extended:
        officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
        take_application(world.rt, officer, case.id)
        decision = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
        result = decide_application(world.rt, officer, case.id, decision)
        assert isinstance(result, Moved)
    approved = world.application(case.id)
    assert approved.status is ApplicationStatus.APPROVED
    support, ticket_id = taken(world, client)
    return world, support, ticket_id, approved


def assert_mode(draft: str, case: Application, *, extended: bool) -> None:
    assert f"Заявка на {format_money(case.amount)} одобрена." in draft
    if extended:
        assert approved_phrase(case.amount) in draft
    else:
        assert "подписать договор" not in draft.lower()
        assert "средства перечисл" not in draft.lower()


@pytest.mark.parametrize("extended", [False, True])
def test_req_fun_005_approved_draft_only_promises_available_actions(*, extended: bool) -> None:
    world, support, ticket_id, case = approved_ticket(extended=extended)
    assert_mode(draft_of(world, support, ticket_id), case, extended=extended)


@pytest.mark.parametrize("extended", [False, True])
def test_req_fun_017_mode_aware_draft_does_not_change_messages_or_decision(
    *, extended: bool
) -> None:
    world, support, ticket_id, case = approved_ticket(extended=extended)
    messages = tuple(world.tables.messages)
    audit = tuple(world.tables.audit)
    for _ in range(2):
        draft_of(world, support, ticket_id)
    assert tuple(world.tables.messages) == messages
    assert tuple(world.tables.audit) == audit
    assert world.application(case.id) == case


@pytest.mark.parametrize("extended", [False, True])
def test_req_fun_017_ticket_page_uses_process_mode_for_approved_draft(*, extended: bool) -> None:
    world, _support, ticket_id, case = approved_ticket(extended=extended)
    browser = Browser(world)
    assert browser.login(SUPPORT).status_code == 303
    response = browser.client.get(f"/bank/support/{ticket_id}")
    assert response.status_code == 200
    assert "Черновик ответа" in response.text
    assert_mode(unescape(response.text), case, extended=extended)
