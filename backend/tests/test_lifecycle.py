"""Путь заявки после подачи: решение, ручное рассмотрение, другие условия, подписание, выдача.

Критерии: docs/features/bank-workplace/spec.md, «Критерии приёмки»; переходы:
docs/architecture/state-machine.md.
"""

from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest
from world import World, bad_bureau, llc_record, no_history

from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
)
from app.application.audit import SYSTEM, AuditDraft
from app.application.lifecycle import (
    Acknowledgement,
    Change,
    Moved,
    accept_counter_offer,
    commit,
    decline_counter_offer,
    sign_contract,
    withdraw_application,
)
from app.application.results import Forbidden, NoAccess, Refused
from app.application.review import (
    OfficerDecision,
    OfficerOutcome,
    decide_application,
    get_bank_card,
    release_application,
    review_queue,
    take_application,
)
from app.domain.audit import AuditAction
from app.domain.base import InvariantError
from app.domain.credit import ApplicationStatus, NeedRequest
from app.domain.dossier import User, UserRole
from app.domain.facts import FactCode
from app.domain.identity import parse_inn, with_checksum
from app.domain.lifecycle import FINAL_STATUSES, TRANSITIONS, ActorKind, can_move
from app.domain.money import Money, TermMonths

NEW_INN = parse_inn(with_checksum("770812346"))
READ = Acknowledgement(read_terms=True)
BAD_INN = parse_inn(with_checksum("770812347"))


@pytest.fixture
def world() -> World:
    w = World()
    for inn in (NEW_INN, BAD_INN):
        w.registry.replies[inn.value] = llc_record()
    w.bureau.replies[NEW_INN.value] = no_history()
    w.bureau.replies[BAD_INN.value] = bad_bureau()
    return w


def manual_application(world: World) -> tuple[User, UUID]:
    """Компания без кредитной истории: система отдаёт заявку специалисту."""
    client = world.register()
    company_id = world.onboard(client, NEW_INN)
    application = world.submit(client, company_id)
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.MANUAL_REVIEW
    return client, application.id


def test_new_application_waits_for_calculation_without_probability(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    assert application.status is ApplicationStatus.IN_PROCESSING
    assert application.probability is None


def test_clear_case_is_approved_automatically_and_recorded(world: World) -> None:
    # REQ-FUN-016: этапы обработки, часть операций автоматическая.
    client = world.register()
    application = world.submit(client, world.onboard(client))
    assert world.decide_in_background() == 1
    decided = world.application(application.id)
    assert decided.status is ApplicationStatus.APPROVED
    assert decided.probability is not None
    actions = [e.action for e in world.tables.audit if e.application_id == application.id]
    assert actions == [AuditAction.APPLICATION_SUBMITTED, AuditAction.AUTO_DECISION]
    system_event = world.tables.audit[-1]
    assert system_event.actor_kind is ActorKind.SYSTEM


def test_borderline_case_goes_to_specialist_with_probability(world: World) -> None:
    # REQ-FUN-016: спорный случай требует участия сотрудника.
    _client, application_id = manual_application(world)
    application = world.application(application_id)
    assert application.probability is not None
    assert application.probability > 0


def test_three_delinquencies_are_rejected_with_plain_reason(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client, BAD_INN)
    application = world.submit(client, company_id, product="overdraft", amount=500_000, term=12)
    world.decide_in_background()
    rejected = world.application(application.id)
    assert rejected.status is ApplicationStatus.REJECTED
    assert rejected.client_note is not None
    assert "просрочки" in rejected.client_note


def other_product(world: World, client: User, company_id: UUID, key: str) -> object:
    need = NeedRequest(amount=Money(amount=Decimal(300_000)), term=TermMonths(value=12))
    request = SubmissionRequest(
        company_id=company_id, product_code="overdraft", need=need, request_key=key
    )
    return submit_application(world.rt, client, request)


def test_company_can_have_open_applications_for_different_products(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client)
    first = world.submit(client, company_id)
    created = other_product(world, client, company_id, "other")
    assert isinstance(created, ApplicationCreated)
    assert created.application.id != first.id
    assert created.application.product_code != first.product_code
    assert world.application(first.id).status is ApplicationStatus.IN_PROCESSING
    assert created.application.status is ApplicationStatus.IN_PROCESSING


def test_second_open_application_for_the_same_product_is_refused(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client)
    world.submit(client, company_id)
    need = NeedRequest(amount=Money(amount=Decimal(500_000)), term=TermMonths(value=12))
    request = SubmissionRequest(
        company_id=company_id, product_code="working-capital", need=need, request_key="again"
    )
    refused = submit_application(world.rt, client, request)
    assert isinstance(refused, SubmissionRefused)
    assert "по этому продукту" in refused.reasons[0].lower()


def test_same_product_can_be_applied_again_after_the_first_is_withdrawn(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client)
    first = world.submit(client, company_id)
    assert isinstance(withdraw_application(world.rt, client, first.id), Moved)
    second = world.submit(client, company_id)
    assert second.id != first.id
    assert second.status is ApplicationStatus.IN_PROCESSING


def test_repeated_request_key_still_returns_the_same_application(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client)
    first = world.submit(client, company_id)
    need = NeedRequest(amount=Money(amount=Decimal(500_000)), term=TermMonths(value=12))
    request = SubmissionRequest(
        company_id=company_id,
        product_code="working-capital",
        need=need,
        request_key=first.request_key,
    )
    again = submit_application(world.rt, client, request)
    assert isinstance(again, ApplicationExists)
    assert again.application.id == first.id


def test_withdrawing_one_application_leaves_the_others_untouched(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client)
    first = world.submit(client, company_id)
    second = other_product(world, client, company_id, "other")
    assert isinstance(second, ApplicationCreated)
    assert isinstance(withdraw_application(world.rt, client, first.id), Moved)
    assert world.application(first.id).status is ApplicationStatus.WITHDRAWN
    assert world.application(second.application.id).status is ApplicationStatus.IN_PROCESSING


def test_officer_takes_and_second_officer_is_refused(world: World) -> None:
    _client, application_id = manual_application(world)
    first = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    second = world.staff(UserRole.CREDIT_OFFICER, "second@example.ru")
    queue = review_queue(world.rt, first)
    assert not isinstance(queue, Forbidden)
    assert [item.application.id for item in queue.waiting] == [application_id]
    assert isinstance(take_application(world.rt, first, application_id), Moved)
    assert isinstance(take_application(world.rt, second, application_id), Refused)
    assert world.application(application_id).assignee_id == first.id


def test_released_application_returns_to_queue(world: World) -> None:
    _client, application_id = manual_application(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    take_application(world.rt, officer, application_id)
    assert isinstance(release_application(world.rt, officer, application_id), Moved)
    queue = review_queue(world.rt, officer)
    assert not isinstance(queue, Forbidden)
    assert [item.application.id for item in queue.waiting] == [application_id]


def test_decision_requires_taking_the_application(world: World) -> None:
    _client, application_id = manual_application(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    decision = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
    assert isinstance(decide_application(world.rt, officer, application_id, decision), Refused)


def test_officer_approval_is_recorded_once_with_actor(world: World) -> None:
    _client, application_id = manual_application(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    take_application(world.rt, officer, application_id)
    decision = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
    assert isinstance(decide_application(world.rt, officer, application_id, decision), Moved)
    repeated = decide_application(world.rt, officer, application_id, decision)
    assert isinstance(repeated, Refused)
    approvals = [e for e in world.tables.audit if e.action is AuditAction.APPROVED]
    assert len(approvals) == 1
    assert approvals[0].actor_id == officer.id
    assert world.application(application_id).status is ApplicationStatus.APPROVED


def test_rejection_needs_explanation_for_client() -> None:
    with pytest.raises(InvariantError):
        OfficerDecision(outcome=OfficerOutcome.REJECT, note="  ")


def test_support_and_client_cannot_decide(world: World) -> None:
    client, application_id = manual_application(world)
    support = world.staff(UserRole.SUPPORT, "support@example.ru")
    decision = OfficerDecision(outcome=OfficerOutcome.APPROVE, note="Условия подтверждены")
    assert isinstance(decide_application(world.rt, support, application_id, decision), Forbidden)
    assert isinstance(decide_application(world.rt, client, application_id, decision), Forbidden)
    assert isinstance(get_bank_card(world.rt, support, application_id), Forbidden)
    assert world.application(application_id).status is ApplicationStatus.MANUAL_REVIEW


def counter(world: World, application_id: UUID, amount: int = 600_000) -> None:
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    take_application(world.rt, officer, application_id)
    decision = OfficerDecision(
        outcome=OfficerOutcome.COUNTER,
        note="Без кредитной истории можем начать с меньшей суммы.",
        amount=Money(amount=Decimal(amount)),
        term=TermMonths(value=24),
    )
    assert isinstance(decide_application(world.rt, officer, application_id, decision), Moved)


def test_counter_offer_accepted_becomes_approval_with_new_terms(world: World) -> None:
    client, application_id = manual_application(world)
    counter(world, application_id)
    offered = world.application(application_id)
    assert offered.status is ApplicationStatus.COUNTER_OFFER
    assert offered.offer is not None
    assert isinstance(accept_counter_offer(world.rt, client, application_id), Moved)
    approved = world.application(application_id)
    assert approved.status is ApplicationStatus.APPROVED
    assert approved.amount == Money(amount=Decimal(600_000))
    assert approved.offer is None


def test_counter_offer_declined_withdraws_application(world: World) -> None:
    client, application_id = manual_application(world)
    counter(world, application_id)
    assert isinstance(decline_counter_offer(world.rt, client, application_id), Moved)
    assert world.application(application_id).status is ApplicationStatus.WITHDRAWN


def test_counter_offer_outside_product_limits_is_refused(world: World) -> None:
    _client, application_id = manual_application(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    take_application(world.rt, officer, application_id)
    decision = OfficerDecision(
        outcome=OfficerOutcome.COUNTER,
        note="Меньше",
        amount=Money(amount=Decimal(10)),
        term=TermMonths(value=24),
    )
    assert isinstance(decide_application(world.rt, officer, application_id, decision), Refused)


def test_signed_contract_is_disbursed_in_background(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    assert isinstance(sign_contract(world.rt, client, application.id, READ), Moved)
    assert world.application(application.id).status is ApplicationStatus.SIGNED
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.DISBURSED


def test_sign_before_approval_is_refused(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    assert isinstance(sign_contract(world.rt, client, application.id, READ), Refused)


def test_client_withdraws_while_processing(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    assert isinstance(withdraw_application(world.rt, client, application.id), Moved)
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.WITHDRAWN


def test_stranger_cannot_act_on_application(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    stranger = world.register("boris@example.ru")
    assert isinstance(withdraw_application(world.rt, stranger, application.id), NoAccess)


def test_stale_version_is_not_saved(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    after = replace(application, version=application.version + 1, status=ApplicationStatus.REJECTED)
    audit = AuditDraft(action=AuditAction.AUTO_DECISION, summary="Повтор")
    with world.storage.transaction() as repos:
        saved = commit(
            repos, world.ids, SYSTEM, Change(before=application, after=after, audit=audit)
        )
    assert not saved
    assert world.application(application.id).status is ApplicationStatus.APPROVED


def test_bank_card_shows_history_with_actors(world: World) -> None:
    _client, application_id = manual_application(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    take_application(world.rt, officer, application_id)
    card = get_bank_card(world.rt, officer, application_id)
    assert not isinstance(card, Forbidden | NoAccess)
    labels = [line.actor_label for line in card.history]
    assert labels == ["Иванова Анна Сергеевна", "Система", "Сотрудникова Мария"]
    assert card.decision is not None
    assert "Нет кредитной истории" in card.decision.bank_reasons


def test_every_status_is_reachable_and_finals_have_no_moves() -> None:
    # REQ-FUN-022, REQ-DOC-005: модель процесса с границами и результатами.
    reachable = {ApplicationStatus.IN_PROCESSING}
    frontier = [ApplicationStatus.IN_PROCESSING]
    while frontier:
        current = frontier.pop()
        for target in TRANSITIONS[current]:
            if target not in reachable:
                reachable.add(target)
                frontier.append(target)
    assert reachable == set(ApplicationStatus)
    assert {
        ApplicationStatus.REJECTED,
        ApplicationStatus.DISBURSED,
        ApplicationStatus.WITHDRAWN,
    } == FINAL_STATUSES


def test_only_named_actor_may_move() -> None:
    assert can_move(ApplicationStatus.MANUAL_REVIEW, ApplicationStatus.APPROVED, ActorKind.OFFICER)
    assert not can_move(
        ApplicationStatus.MANUAL_REVIEW, ApplicationStatus.APPROVED, ActorKind.SUPPORT
    )
    assert not can_move(
        ApplicationStatus.IN_PROCESSING, ApplicationStatus.APPROVED, ActorKind.CLIENT
    )


def test_signing_needs_acknowledgement(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    unread = Acknowledgement(read_terms=False)
    assert isinstance(sign_contract(world.rt, client, application.id, unread), Refused)
    assert world.application(application.id).status is ApplicationStatus.APPROVED


def test_declining_without_counter_offer_is_refused(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    assert isinstance(decline_counter_offer(world.rt, client, application.id), Refused)
    assert world.application(application.id).status is ApplicationStatus.APPROVED


def test_decision_failure_hands_application_to_specialist(world: World) -> None:
    client = world.register()
    first = world.submit(client, world.onboard(client))
    broken = replace(
        first,
        snapshot=tuple(
            replace(entry, value="не число") if entry.code is FactCode.REVENUE_12M else entry
            for entry in first.snapshot
        ),
    )
    world.tables.applications = [broken]
    world.decide_in_background()
    handed = world.application(first.id)
    assert handed.status is ApplicationStatus.MANUAL_REVIEW
    event = world.tables.audit[-1]
    assert event.reason is not None
    assert "не удалось" in event.reason


def test_unexpected_failure_does_not_block_decisions_or_disbursement(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = world.register()
    signed_application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    assert isinstance(sign_contract(world.rt, client, signed_application.id, READ), Moved)
    other = world.register("boris@example.ru")
    waiting = world.submit(other, world.onboard(other, NEW_INN))

    def broken(*_args: object) -> bool:
        raise TypeError("сбой расчёта")

    monkeypatch.setattr("app.application.lifecycle._decide", broken)
    world.decide_in_background()
    assert world.application(signed_application.id).status is ApplicationStatus.DISBURSED
    assert world.application(waiting.id).status is ApplicationStatus.MANUAL_REVIEW


def test_repeated_signing_is_not_an_error(world: World) -> None:
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    assert isinstance(sign_contract(world.rt, client, application.id, READ), Moved)
    assert isinstance(sign_contract(world.rt, client, application.id, READ), Moved)
    assert len([e for e in world.tables.audit if e.action is AuditAction.SIGNED]) == 1


def test_repeated_acceptance_explains_that_the_offer_is_closed(world: World) -> None:
    client, application_id = manual_application(world)
    counter(world, application_id)
    assert isinstance(accept_counter_offer(world.rt, client, application_id), Moved)
    again = accept_counter_offer(world.rt, client, application_id)
    assert isinstance(again, Refused)
    assert "уже закрыто" in again.reason


def test_counter_offer_above_requested_amount_is_refused(world: World) -> None:
    _client, application_id = manual_application(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, "first@example.ru")
    take_application(world.rt, officer, application_id)
    decision = OfficerDecision(
        outcome=OfficerOutcome.COUNTER,
        note="Больше",
        amount=Money(amount=Decimal(2_000_000)),
        term=TermMonths(value=24),
    )
    refused = decide_application(world.rt, officer, application_id, decision)
    assert isinstance(refused, Refused)
    assert "больше запрошенной" in refused.reason
