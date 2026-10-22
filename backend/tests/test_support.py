"""Поддержка и доступ к компании.

Критерии поддержки: docs/features/bank-workplace/spec.md, «Критерии приёмки» (очередь, взятие,
возврат, исправление ФИО). Доступ: docs/architecture/client-data-flow.md, «Доступ к компании».
"""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from world import LLC_INN, World, good_bureau, llc_record

from app.application.access import (
    Member,
    accept_invitation,
    grant_access,
    invite_member,
    list_invitations,
    request_access,
)
from app.application.applications import SubmissionRefused, SubmissionRequest, submit_application
from app.application.company_steps import CompanyTaken, start_company
from app.application.dossier import load_dossier
from app.application.results import Forbidden, NoAccess, Refused, Saved
from app.application.support import (
    NameCorrection,
    NewTicket,
    TicketSaved,
    Upload,
    clean_filename,
    close_ticket,
    correct_name,
    get_attachment,
    get_ticket,
    open_ticket,
    post_message,
    return_ticket,
    support_queue,
    take_ticket,
)
from app.domain.audit import AuditAction
from app.domain.base import InvariantError
from app.domain.credit import NeedRequest
from app.domain.dossier import MembershipStatus, User, UserRole
from app.domain.identity import parse_email, parse_inn, parse_person_name, with_checksum
from app.domain.money import Money, TermMonths
from app.domain.support import TicketTopic
from app.logic.readiness import BlockerKind

PDF = b"%PDF-1.4 synthetic passport scan"
MISMATCH_INN = parse_inn(with_checksum("770812348"))
EXE = b"MZ\x90\x00 not a document"


def ticket(world: World, client: User, upload: Upload | None = None) -> UUID:
    new = NewTicket(
        topic=TicketTopic.NAME_CORRECTION,
        subject="Сменила фамилию",
        text="Прошу исправить фамилию, документ приложила.",
        upload=upload,
    )
    result = open_ticket(world.rt, client, new)
    assert isinstance(result, TicketSaved)
    return result.ticket.id


@pytest.fixture
def world() -> World:
    return World()


def test_ticket_with_file_is_visible_to_client_and_support(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client, Upload(filename="паспорт.pdf", content=PDF))
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    for viewer in (client, support):
        view = get_ticket(world.rt, viewer, ticket_id)
        assert not isinstance(view, NoAccess)
        assert view.has_client_file


def test_file_type_is_checked_by_content(world: World) -> None:
    client = world.register()
    with pytest.raises(InvariantError):
        ticket(world, client, Upload(filename="passport.pdf", content=EXE))
    assert world.tables.tickets == []


def test_filename_is_cleaned() -> None:
    assert clean_filename("../../etc/passwd") == "passwd"
    assert clean_filename("C:\\docs\\скан <1>.pdf") == "скан _1_.pdf"
    assert clean_filename("...") == "document"


def test_other_client_cannot_read_ticket_or_file(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client, Upload(filename="scan.pdf", content=PDF))
    stranger = world.register("boris@example.ru")
    assert isinstance(get_ticket(world.rt, stranger, ticket_id), NoAccess)
    attachment_id = world.tables.attachments[0].id
    assert isinstance(get_attachment(world.rt, stranger, attachment_id), NoAccess)
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    assert isinstance(get_attachment(world.rt, officer, attachment_id), NoAccess)


def test_queue_is_oldest_first_and_return_keeps_order(world: World) -> None:
    first = ticket(world, world.register())
    world.clock.advance(timedelta(minutes=1))
    second = ticket(world, world.register("boris@example.ru"))
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    take_ticket(world.rt, support, first)
    queue = support_queue(world.rt, support)
    assert not isinstance(queue, Forbidden)
    assert [item.ticket.id for item in queue.waiting] == [second]
    assert [item.ticket.id for item in queue.mine] == [first]
    world.clock.advance(timedelta(minutes=5))
    assert isinstance(return_ticket(world.rt, support, first), TicketSaved)
    queue = support_queue(world.rt, support)
    assert not isinstance(queue, Forbidden)
    assert [item.ticket.id for item in queue.waiting] == [first, second]


def test_taken_ticket_cannot_be_taken_by_another(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client)
    first = world.staff(UserRole.SUPPORT, "first@example.ru")
    second = world.staff(UserRole.SUPPORT, "second@example.ru")
    assert isinstance(take_ticket(world.rt, first, ticket_id), TicketSaved)
    assert isinstance(take_ticket(world.rt, second, ticket_id), Refused)
    assert isinstance(post_message(world.rt, second, ticket_id, "Здравствуйте", None), Refused)


def test_officer_has_no_support_queue(world: World) -> None:
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    assert isinstance(support_queue(world.rt, officer), Forbidden)


def mismatch_company(world: World, client: User) -> UUID:
    """Реестр знает руководителя под прежней фамилией: подача закрыта до исправления ФИО."""
    world.registry.replies[MISMATCH_INN.value] = llc_record(head_name="Петрова Анна Сергеевна")
    world.bureau.replies[MISMATCH_INN.value] = good_bureau()
    return world.onboard(client, MISMATCH_INN)


def blockers(world: World, client: User, company_id: UUID) -> set[BlockerKind]:
    dossier = load_dossier(world.rt, client, company_id)
    assert not isinstance(dossier, NoAccess)
    return {blocker.kind for blocker in dossier.readiness.blockers}


def correction() -> NameCorrection:
    return NameCorrection(
        name=parse_person_name("Петрова", "Анна", "Сергеевна"),
        reason="Свидетельство о браке, приложено клиентом",
    )


def test_name_correction_needs_client_file(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client)
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    take_ticket(world.rt, support, ticket_id)
    assert isinstance(correct_name(world.rt, support, ticket_id, correction()), Refused)


def test_name_correction_unblocks_submission_and_is_audited(world: World) -> None:
    client = world.register()
    company_id = mismatch_company(world, client)
    assert BlockerKind.REPRESENTATIVE_MISMATCH in blockers(world, client, company_id)
    ticket_id = ticket(world, client, Upload(filename="marriage.pdf", content=PDF))
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    take_ticket(world.rt, support, ticket_id)
    assert isinstance(correct_name(world.rt, support, ticket_id, correction()), TicketSaved)
    with world.storage.transaction() as repos:
        updated = repos.users.find_by_id(client.id)
    assert updated is not None
    assert updated.name.full == "Петрова Анна Сергеевна"
    assert BlockerKind.REPRESENTATIVE_MISMATCH not in blockers(world, updated, company_id)
    event = next(e for e in world.tables.audit if e.action is AuditAction.NAME_CORRECTED)
    assert "Иванова Анна Сергеевна" in event.summary
    assert event.reason == "Свидетельство о браке, приложено клиентом"
    assert event.actor_id == support.id


def test_support_cannot_correct_name_in_ticket_of_another(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client, Upload(filename="scan.pdf", content=PDF))
    first = world.staff(UserRole.SUPPORT, "first@example.ru")
    second = world.staff(UserRole.SUPPORT, "second@example.ru")
    take_ticket(world.rt, first, ticket_id)
    assert isinstance(correct_name(world.rt, second, ticket_id, correction()), Refused)


def test_staff_cannot_open_client_tickets(world: World) -> None:
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    new = NewTicket(topic=TicketTopic.QUESTION, subject="Вопрос", text="Текст")
    assert isinstance(open_ticket(world.rt, support, new), Forbidden)


def test_access_request_granted_by_owner(world: World) -> None:
    owner = world.register()
    company_id = world.onboard(owner)
    colleague = world.register("boris@example.ru")
    assert isinstance(start_company(world.rt, colleague, LLC_INN), CompanyTaken)
    assert isinstance(request_access(world.rt, colleague, LLC_INN), Saved)
    assert isinstance(load_dossier(world.rt, colleague, company_id), NoAccess)
    member = Member(company_id=company_id, user_id=colleague.id)
    assert isinstance(grant_access(world.rt, owner, member), Saved)
    dossier = load_dossier(world.rt, colleague, company_id)
    assert not isinstance(dossier, NoAccess)
    assert not dossier.is_owner


def test_member_sees_dossier_but_cannot_submit(world: World) -> None:
    owner = world.register()
    company_id = world.onboard(owner)
    colleague = world.register("boris@example.ru")
    request_access(world.rt, colleague, LLC_INN)
    grant_access(world.rt, owner, Member(company_id=company_id, user_id=colleague.id))
    need = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))
    request = SubmissionRequest(
        company_id=company_id, product_code="working-capital", need=need, request_key="k"
    )
    assert isinstance(submit_application(world.rt, colleague, request), SubmissionRefused)


def test_only_owner_answers_requests(world: World) -> None:
    owner = world.register()
    company_id = world.onboard(owner)
    colleague = world.register("boris@example.ru")
    request_access(world.rt, colleague, LLC_INN)
    result = grant_access(world.rt, colleague, Member(company_id=company_id, user_id=colleague.id))
    assert isinstance(result, NoAccess)


def test_invitation_accepted(world: World) -> None:
    owner = world.register()
    company_id = world.onboard(owner)
    colleague = world.register("boris@example.ru")
    assert isinstance(
        invite_member(world.rt, owner, company_id, parse_email("boris@example.ru")), Saved
    )
    invitations = list_invitations(world.rt, colleague)
    assert [i.company.id for i in invitations] == [company_id]
    assert isinstance(accept_invitation(world.rt, colleague, company_id), Saved)
    with world.storage.transaction() as repos:
        membership = repos.companies.find_membership(colleague.id, company_id)
    assert membership is not None
    assert membership.status is MembershipStatus.ACTIVE


def test_invitation_to_unknown_address_looks_the_same(world: World) -> None:
    owner = world.register()
    company_id = world.onboard(owner)
    result = invite_member(world.rt, owner, company_id, parse_email("nobody@example.ru"))
    assert isinstance(result, Saved)


def test_client_has_one_chat_and_new_letter_goes_into_it(world: World) -> None:
    client = world.register()
    first = ticket(world, client)
    again = open_ticket(
        world.rt,
        client,
        NewTicket(topic=TicketTopic.QUESTION, subject="Другая тема", text="Ещё вопрос"),
    )
    assert isinstance(again, TicketSaved)
    assert again.ticket.id == first
    assert len(world.tables.tickets) == 1
    assert len(world.tables.messages) == 2


def test_client_message_reopens_closed_chat_and_keeps_priority(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client)
    created_at = world.tables.tickets[0].created_at
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    take_ticket(world.rt, support, ticket_id)
    assert isinstance(close_ticket(world.rt, support, ticket_id), TicketSaved)
    assert isinstance(post_message(world.rt, support, ticket_id, "Ответ", None), Refused)
    world.clock.advance(timedelta(hours=2))
    assert isinstance(post_message(world.rt, client, ticket_id, "Ещё вопрос", None), TicketSaved)
    reopened = world.tables.tickets[0]
    assert reopened.is_open
    assert reopened.assignee_id is None
    assert reopened.created_at == created_at
    queue = support_queue(world.rt, support)
    assert not isinstance(queue, Forbidden)
    assert [item.ticket.id for item in queue.waiting] == [ticket_id]
    assert AuditAction.TICKET_REOPENED in [e.action for e in world.tables.audit]
