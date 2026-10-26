"""Кредитная политика: критерии docs/features/credit-policy/spec.md.

REQ-FUN-014, REQ-FUN-022, REQ-QLT-012, REQ-QLT-018, REQ-QLT-011, REQ-DMO-004.
"""

import re
from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from browser import Browser
from test_bank_web import staff_browser
from test_web import signed_in
from test_what_if import TERM, bureau, client, dossier_of
from world import World, llc_record

from app.application.demo import DEMO_PASSWORD, ensure_demo_users
from app.application.lifecycle import Moved, accept_counter_offer
from app.application.policy import (
    PolicyBacktest,
    PolicyDraft,
    PolicyPage,
    activate_policy,
    active_policy,
    backtest_policy,
    create_policy_draft,
    discard_policy,
    policy_page,
    restore_policy,
)
from app.application.results import Forbidden, Refused
from app.application.review import (
    BankCard,
    OfficerDecision,
    OfficerOutcome,
    Replay,
    decide_application,
    get_bank_card,
    replay_decision,
    take_application,
)
from app.application.whatif import instant_amounts
from app.domain.audit import AuditAction, AuditScope
from app.domain.base import InvariantError
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import User, UserRole
from app.domain.identity import parse_inn, with_checksum
from app.domain.money import Money, TermMonths
from app.domain.policy import (
    BUILTIN_POLICY,
    PolicyParams,
    PolicyStatus,
    PolicyVersion,
    label_number,
)
from app.domain.system import OpsConfig
from app.web.forms import FieldError, PolicyForm, parse_policy

STRICT = replace(BUILTIN_POLICY, auto_approve_from=100)
NOTE = "Проверяем более строгую оценку риска"
EXTREME_FORM_VALUES = (
    ("auto_approve_from", "9" * 4301),
    ("auto_reject_below", "9" * 4301),
    ("reject_delinquencies", "9" * 4301),
    ("auto_payment_share", "1e999999999"),
)
EXTREME_FORM_IDS = (
    "approve-too-long",
    "reject-too-long",
    "delinquencies-too-long",
    "share-exponent",
)


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def author(world: World) -> User:
    return world.staff(UserRole.RISK_MANAGER, "author@example.ru")


@pytest.fixture
def officer(world: World) -> User:
    return world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")


@pytest.fixture
def reviewer(world: World) -> User:
    return world.staff(UserRole.RISK_MANAGER, "reviewer@example.ru")


def draft(world: World, officer: User, params: PolicyParams = STRICT) -> PolicyVersion:
    result = create_policy_draft(world.rt, officer, PolicyDraft(params=params, note=NOTE))
    assert isinstance(result, PolicyVersion), result
    return result


def approved(world: World) -> Application:
    user, company = client(world, reply=bureau(score=500))
    application = world.submit(user, company)
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.APPROVED
    return world.application(application.id)


def auto_label(world: World, application_id: UUID) -> str | None:
    return next(
        event.rules_version
        for event in reversed(world.tables.audit)
        if event.application_id == application_id and event.action is AuditAction.AUTO_DECISION
    )


@pytest.mark.parametrize(
    "params",
    [
        PolicyParams(
            auto_approve_from=1,
            auto_reject_below=0,
            reject_delinquencies=1,
            auto_payment_share=Decimal("0.05"),
        ),
        PolicyParams(
            auto_approve_from=100,
            auto_reject_below=99,
            reject_delinquencies=12,
            auto_payment_share=Decimal("0.40"),
        ),
    ],
)
def test_req_fun_022_policy_accepts_boundary_parameters(params: PolicyParams) -> None:
    assert replace(params) == params


@pytest.mark.parametrize(
    ("approve", "reject", "delinquencies", "share"),
    [
        (0, 0, 3, "0.3"),
        (101, 35, 3, "0.3"),
        (70, -1, 3, "0.3"),
        (70, 70, 3, "0.3"),
        (70, 35, 0, "0.3"),
        (70, 35, 13, "0.3"),
        (70, 35, 3, "0.049"),
        (70, 35, 3, "0.401"),
        (70, 35, 3, "NaN"),
        (70, 35, 3, "Infinity"),
        (70, 35, 3, "-Infinity"),
    ],
)
def test_req_fun_022_policy_rejects_invalid_parameters(
    approve: int,
    reject: int,
    delinquencies: int,
    share: str,
) -> None:
    with pytest.raises(InvariantError):
        PolicyParams(
            auto_approve_from=approve,
            auto_reject_below=reject,
            reject_delinquencies=delinquencies,
            auto_payment_share=Decimal(share),
        )


@pytest.mark.parametrize("note", ["", "   ", "а" * 501])
def test_req_fun_022_draft_requires_reason_within_limit(note: str) -> None:
    with pytest.raises(InvariantError):
        PolicyDraft(params=STRICT, note=note)


def test_req_fun_022_draft_accepts_reason_at_limit() -> None:
    assert PolicyDraft(params=STRICT, note="а" * 500).note == "а" * 500


@pytest.mark.parametrize(
    "label",
    ["policy-²", "policy-" + "9" * 4301, "policy-2147483648"],
    ids=["unicode-digit", "too-long", "int32-overflow"],
)
def test_req_fun_022_invalid_version_labels_are_not_numbers(label: str) -> None:
    assert label_number(label) is None


@pytest.mark.parametrize(("field", "value"), EXTREME_FORM_VALUES, ids=EXTREME_FORM_IDS)
def test_req_fun_022_extreme_form_numbers_raise_field_error(field: str, value: str) -> None:
    form = PolicyForm(
        csrf="",
        auto_approve_from="100",
        auto_reject_below="35",
        reject_delinquencies="3",
        auto_payment_share="30",
        note=NOTE,
    )

    with pytest.raises(FieldError) as raised:
        parse_policy(replace(form, **{field: value}))

    assert raised.value.field == field


def test_req_fun_022_create_draft_assigns_number_and_audits_reason(
    world: World, author: User
) -> None:
    created = draft(world, author)

    assert (created.number, created.label, created.status, created.params) == (
        2,
        "policy-2",
        PolicyStatus.DRAFT,
        STRICT,
    )
    event = world.tables.audit[-1]
    assert event.action is AuditAction.POLICY_DRAFTED
    assert event.actor_id == author.id
    assert event.reason == NOTE
    assert created.label in event.summary


def test_req_fun_022_unchanged_policy_creates_no_draft(world: World, author: User) -> None:
    result = create_policy_draft(world.rt, author, PolicyDraft(params=BUILTIN_POLICY, note=NOTE))

    assert isinstance(result, Refused)
    assert "совпадают" in result.reason
    assert world.tables.policies == []


def test_req_fun_022_second_draft_is_refused(world: World, author: User, reviewer: User) -> None:
    first = draft(world, author)
    before = list(world.tables.audit)

    result = create_policy_draft(world.rt, reviewer, PolicyDraft(params=STRICT, note=NOTE))

    assert isinstance(result, Refused)
    assert world.tables.policies == [first]
    assert world.tables.audit == before


def test_req_fun_022_author_cannot_activate_own_draft(world: World, author: User) -> None:
    created = draft(world, author)
    before = (list(world.tables.policies), list(world.tables.audit))

    result = activate_policy(world.rt, author, created.id)

    assert isinstance(result, Refused)
    assert "двух ключей" in result.reason
    assert (world.tables.policies, world.tables.audit) == before


def test_req_fun_022_other_officer_activates_and_retires_previous(
    world: World,
    author: User,
    reviewer: User,
) -> None:
    first = draft(world, author)
    assert isinstance(activate_policy(world.rt, reviewer, first.id), PolicyVersion)
    second = draft(world, author, replace(STRICT, auto_payment_share=Decimal("0.2")))

    result = activate_policy(world.rt, reviewer, second.id)

    assert isinstance(result, PolicyVersion)
    assert result.status is PolicyStatus.ACTIVE
    assert result.activated_by == reviewer.id
    with world.storage.transaction() as repos:
        old = repos.policies.find_by_id(first.id)
        assert old is not None
        assert old.status is PolicyStatus.RETIRED
        assert repos.policies.active() == result
    assert world.tables.audit[-1].action is AuditAction.POLICY_ACTIVATED
    assert second.label in world.tables.audit[-1].summary


def test_req_fun_022_repeated_activation_changes_neither_policy_nor_audit(
    world: World,
    author: User,
    reviewer: User,
) -> None:
    created = draft(world, author)
    assert isinstance(activate_policy(world.rt, reviewer, created.id), PolicyVersion)
    before = (list(world.tables.policies), list(world.tables.audit))

    result = activate_policy(world.rt, reviewer, created.id)

    assert isinstance(result, Refused)
    assert (world.tables.policies, world.tables.audit) == before


def test_req_fun_022_discard_preserves_active_and_next_number(world: World, author: User) -> None:
    created = draft(world, author)

    result = discard_policy(world.rt, author, created.id)

    assert isinstance(result, PolicyVersion)
    assert result.status is PolicyStatus.DISCARDED
    with world.storage.transaction() as repos:
        assert active_policy(repos).params == BUILTIN_POLICY
    assert world.tables.audit[-1].action is AuditAction.POLICY_DISCARDED
    assert draft(world, author).number == 3


@pytest.mark.parametrize("label", ["decision-1", "policy-2"])
def test_req_fun_022_restore_creates_a_draft_requiring_second_key(
    world: World,
    author: User,
    reviewer: User,
    label: str,
) -> None:
    first = draft(world, author)
    activate_policy(world.rt, reviewer, first.id)
    second = draft(world, author, replace(STRICT, auto_payment_share=Decimal("0.2")))
    activate_policy(world.rt, reviewer, second.id)

    result = restore_policy(world.rt, author, label)

    assert isinstance(result, PolicyVersion)
    assert result.status is PolicyStatus.DRAFT
    assert result.params == (BUILTIN_POLICY if label == "decision-1" else STRICT)
    assert result.note == f"Возврат к {label}"
    assert isinstance(activate_policy(world.rt, author, result.id), Refused)
    with world.storage.transaction() as repos:
        assert repos.policies.active() is not None
        assert active_policy(repos).label == second.label


def test_req_fun_022_restore_unknown_label_is_refused(world: World, author: User) -> None:
    assert isinstance(restore_policy(world.rt, author, "policy-999"), Refused)
    assert world.tables.policies == []


def test_req_fun_022_active_policy_params_are_immutable(
    world: World,
    author: User,
    reviewer: User,
) -> None:
    created = draft(world, author)
    active = activate_policy(world.rt, reviewer, created.id)
    assert isinstance(active, PolicyVersion)

    with pytest.raises(FrozenInstanceError):
        # Проверка запрета присваивания во время выполнения.
        active.params = BUILTIN_POLICY  # type: ignore[misc]


def test_req_fun_022_version_number_below_two_is_invalid(world: World, author: User) -> None:
    created = draft(world, author)

    with pytest.raises(InvariantError):
        replace(created, number=1)


def test_req_fun_022_repository_status_change_requires_expected_status(
    world: World,
    author: User,
) -> None:
    created = draft(world, author)
    with world.storage.transaction() as repos:
        assert not repos.policies.set_status(
            created.id,
            PolicyStatus.DISCARDED,
            expected_status=PolicyStatus.ACTIVE,
        )
        assert repos.policies.find_by_id(created.id) == created


def test_req_fun_014_builtin_then_active_policy_applies_only_to_new_decisions(
    world: World,
    author: User,
    reviewer: User,
) -> None:
    original = approved(world)
    assert auto_label(world, original.id) == "decision-1"
    created = draft(world, author)
    activate_policy(world.rt, reviewer, created.id)
    with world.storage.transaction() as repos:
        user = repos.users.find_by_id(original.created_by)
    assert user is not None
    other_inn = parse_inn(with_checksum("770812346"))
    world.registry.replies[other_inn.value] = llc_record()
    world.bureau.replies[other_inn.value] = bureau(score=500)
    fresh = world.submit(user, world.onboard(user, other_inn))

    world.decide_in_background()

    assert world.application(original.id) == original
    assert world.application(fresh.id).status is ApplicationStatus.MANUAL_REVIEW
    assert auto_label(world, fresh.id) == created.label


def test_req_qlt_012_replay_uses_recorded_policy_after_active_policy_changes(
    world: World,
    author: User,
    reviewer: User,
    officer: User,
) -> None:
    original = approved(world)
    created = draft(world, author)
    activate_policy(world.rt, reviewer, created.id)

    result = replay_decision(world.rt, officer, original.id)

    assert isinstance(result, Replay)
    assert result.matches
    assert result.recorded_version == "decision-1"
    assert result.current_version == created.label
    assert result.version_changed
    assert world.application(original.id) == original


def test_req_qlt_012_replay_refuses_unknown_recorded_version(
    world: World, reviewer: User, officer: User
) -> None:
    original = approved(world)
    world.tables.audit = [
        replace(event, rules_version="policy-999")
        if event.application_id == original.id and event.action is AuditAction.AUTO_DECISION
        else event
        for event in world.tables.audit
    ]

    result = replay_decision(world.rt, officer, original.id)

    assert isinstance(result, Refused)
    assert "policy-999" in result.reason
    assert world.application(original.id) == original


def test_req_qlt_012_replay_resolves_retired_saved_policy(
    world: World,
    author: User,
    reviewer: User,
    officer: User,
) -> None:
    original_policy = draft(
        world, author, replace(BUILTIN_POLICY, auto_payment_share=Decimal("0.25"))
    )
    activate_policy(world.rt, reviewer, original_policy.id)
    original = approved(world)
    current = draft(world, author)
    activate_policy(world.rt, reviewer, current.id)

    result = replay_decision(world.rt, officer, original.id)

    assert isinstance(result, Replay)
    assert result.matches
    assert result.recorded_version == original_policy.label
    assert result.current_version == current.label
    assert result.version_changed


def test_req_qlt_012_replay_detects_inconsistent_recorded_status(
    world: World,
    reviewer: User,
    officer: User,
) -> None:
    original = approved(world)
    world.tables.audit = [
        replace(event, to_status=ApplicationStatus.REJECTED.value)
        if event.application_id == original.id and event.action is AuditAction.AUTO_DECISION
        else event
        for event in world.tables.audit
    ]

    result = replay_decision(world.rt, officer, original.id)

    assert isinstance(result, Replay)
    assert not result.matches
    assert result.recorded_status == ApplicationStatus.REJECTED.value
    assert result.recomputed_status == ApplicationStatus.APPROVED.value
    assert not result.version_changed


def accepted_counter(world: World, officer: User) -> Application:
    user, company = client(world, reply=bureau(score=500))
    application = world.submit(user, company, amount=4_000_000)
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.MANUAL_REVIEW
    take_application(world.rt, officer, application.id)
    counter = OfficerDecision(
        outcome=OfficerOutcome.COUNTER,
        note="Предлагаем сумму в пределах лимита автоматического одобрения",
        amount=Money(amount=Decimal(1_000_000)),
        term=TermMonths(value=24),
    )
    assert isinstance(decide_application(world.rt, officer, application.id, counter), Moved)
    assert isinstance(accept_counter_offer(world.rt, user, application.id), Moved)
    return world.application(application.id)


def test_req_qlt_012_replay_after_accepted_counter_uses_original_terms(
    world: World,
    reviewer: User,
    officer: User,
) -> None:
    application = accepted_counter(world, officer)
    assert application.amount == Money(amount=Decimal(1_000_000))

    result = replay_decision(world.rt, officer, application.id)

    assert isinstance(result, Replay)
    assert result.matches
    assert result.recorded_status == ApplicationStatus.MANUAL_REVIEW.value
    assert result.recomputed_status == ApplicationStatus.MANUAL_REVIEW.value
    assert world.application(application.id) == application


def test_req_qlt_012_replay_refuses_legacy_counter_without_original_terms(
    world: World,
    reviewer: User,
    officer: User,
) -> None:
    application = accepted_counter(world, officer)
    world.tables.applications = [replace(application, decision_terms=None)]

    result = replay_decision(world.rt, officer, application.id)

    assert isinstance(result, Refused)
    assert "Исходные условия" in result.reason
    assert "не сохранены" in result.reason


def test_req_fun_022_backtest_reports_legacy_counter_as_unavailable(
    world: World,
    reviewer: User,
    officer: User,
) -> None:
    application = accepted_counter(world, officer)
    world.tables.applications = [replace(application, decision_terms=None)]

    result = backtest_policy(world.rt, reviewer, STRICT)

    assert isinstance(result, PolicyBacktest)
    assert result.checked == 0
    assert result.unavailable == 1
    assert result.examples == ()


def test_req_fun_022_backtest_example_shows_original_counter_amount(
    world: World,
    reviewer: User,
    officer: User,
) -> None:
    application = accepted_counter(world, officer)
    policy = replace(BUILTIN_POLICY, auto_approve_from=100, auto_reject_below=99)

    result = backtest_policy(world.rt, reviewer, policy)

    assert isinstance(result, PolicyBacktest)
    assert result.checked == 1
    assert len(result.examples) == 1
    example = result.examples[0]
    assert example.application_id == application.id
    assert example.amount == Money(amount=Decimal(4_000_000))
    assert example.before.value == "manual"
    assert example.after.value == "reject"


def test_req_fun_022_card_shows_active_thresholds_and_version(
    world: World,
    author: User,
    reviewer: User,
    officer: User,
) -> None:
    original = approved(world)
    created = draft(world, author)
    activate_policy(world.rt, reviewer, created.id)

    card = get_bank_card(world.rt, officer, original.id)

    assert isinstance(card, BankCard)
    assert card.rules_version == created.label
    assert card.rules[2].threshold == "не ниже 100"


def test_req_fun_022_instant_amounts_use_active_policy(
    world: World,
    author: User,
    reviewer: User,
) -> None:
    user, company = client(world, reply=bureau(score=500))
    dossier = dossier_of(world, user, company)
    assert instant_amounts(world.rt, dossier, TERM)
    created = draft(world, author)
    activate_policy(world.rt, reviewer, created.id)

    assert instant_amounts(world.rt, dossier, TERM) == ()


def test_req_fun_022_backtest_skips_withdrawn_and_processing_and_preserves_data(
    world: World,
    author: User,
) -> None:
    original = approved(world)
    world.tables.applications.extend(
        [
            replace(original, id=world.ids.new_id(), status=ApplicationStatus.WITHDRAWN),
            replace(original, id=world.ids.new_id(), status=ApplicationStatus.IN_PROCESSING),
        ]
    )
    before = (list(world.tables.applications), list(world.tables.audit))

    result = backtest_policy(world.rt, author, STRICT)

    assert isinstance(result, PolicyBacktest)
    assert result.checked == 1
    assert [
        (line.before.value, line.after.value, line.count)
        for line in result.transitions
        if line.count
    ] == [("approve", "manual", 1)]
    assert (result.approved_delta, result.rejected_delta) == (-1, 0)
    assert [item.application_id for item in result.examples] == [original.id]
    assert (world.tables.applications, world.tables.audit) == before


def test_req_fun_022_backtest_uses_latest_300_and_limits_examples(
    world: World, author: User
) -> None:
    original = approved(world)
    world.tables.applications = [
        replace(
            original,
            id=world.ids.new_id(),
            risk_points=90 if index else 20,
            created_at=original.created_at + timedelta(seconds=index),
            updated_at=original.updated_at + timedelta(seconds=index),
        )
        for index in range(301)
    ]

    result = backtest_policy(world.rt, author, STRICT)

    assert isinstance(result, PolicyBacktest)
    assert result.checked == 300
    assert (result.approved_delta, result.rejected_delta) == (-300, 0)
    assert len(result.examples) == 10
    assert world.tables.applications[0].id not in {item.application_id for item in result.examples}


@pytest.mark.parametrize("role", [UserRole.SUPPORT, UserRole.CLIENT])
def test_req_qlt_011_other_roles_cannot_manage_policy(world: World, role: UserRole) -> None:
    user = world.staff(role, "outsider@example.ru")

    assert isinstance(
        create_policy_draft(world.rt, user, PolicyDraft(params=STRICT, note=NOTE)), Forbidden
    )
    assert isinstance(backtest_policy(world.rt, user, STRICT), Forbidden)
    assert world.tables.policies == []


def test_req_qlt_011_other_roles_cannot_activate_discard_or_restore(
    world: World,
    author: User,
) -> None:
    created = draft(world, author)
    support = world.staff(UserRole.SUPPORT, "forbidden-policy@example.ru")
    before = (list(world.tables.policies), list(world.tables.audit))

    assert isinstance(activate_policy(world.rt, support, created.id), Forbidden)
    assert isinstance(discard_policy(world.rt, support, created.id), Forbidden)
    assert isinstance(restore_policy(world.rt, support, "decision-1"), Forbidden)
    assert (world.tables.policies, world.tables.audit) == before


def test_req_qlt_012_policy_audit_is_visible_only_in_application_scope(
    world: World,
    author: User,
) -> None:
    created = draft(world, author)

    with world.storage.transaction() as repos:
        applications = repos.audit.list_recent(AuditScope.APPLICATIONS, 100)
        support = repos.audit.list_recent(AuditScope.SUPPORT, 100)

    assert applications[-1].action is AuditAction.POLICY_DRAFTED
    assert created.label in applications[-1].summary
    assert support == ()


@pytest.mark.parametrize("extended", [True, False])
def test_req_fun_022_policy_page_and_navigation_obey_process_mode(*, extended: bool) -> None:
    world = World(extended_process=extended)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "navigation@example.ru")

    page = officer.client.get("/bank/applications")
    policy = officer.client.get("/bank/policy")

    assert ('href="/bank/policy"' in page.text) is extended
    assert policy.status_code == (200 if extended else 404)
    if extended:
        assert "decision-1" in policy.text


def test_req_qlt_011_support_policy_page_is_forbidden(world: World) -> None:
    support = staff_browser(world, UserRole.SUPPORT, "support-policy@example.ru")
    assert support.client.get("/bank/policy").status_code == 403


def test_req_qlt_011_client_is_sent_to_staff_login(world: World) -> None:
    browser = signed_in(world)
    response = browser.client.get("/bank/policy")
    assert response.status_code == 303
    assert urlsplit(response.headers["location"]).path == "/login"
    assert browser.client.get(response.headers["location"]).status_code == 200


def test_req_fun_022_credit_officer_cannot_change_policy(world: World, author: User) -> None:
    created = draft(world, author)
    officer = world.staff(UserRole.CREDIT_OFFICER, "view-only@example.ru")
    before = (list(world.tables.policies), list(world.tables.audit))

    assert isinstance(
        create_policy_draft(world.rt, officer, PolicyDraft(params=STRICT, note=NOTE)), Forbidden
    )
    assert isinstance(activate_policy(world.rt, officer, created.id), Forbidden)
    assert isinstance(discard_policy(world.rt, officer, created.id), Forbidden)
    assert isinstance(restore_policy(world.rt, officer, "decision-1"), Forbidden)
    assert isinstance(policy_page(world.rt, officer), PolicyPage)
    assert isinstance(backtest_policy(world.rt, officer, STRICT), PolicyBacktest)
    assert (world.tables.policies, world.tables.audit) == before


def test_req_fun_022_web_policy_page_is_view_only_for_the_credit_officer(world: World) -> None:
    viewer = staff_browser(world, UserRole.CREDIT_OFFICER, "web-viewer@example.ru")
    created = draft(world, world.staff(UserRole.RISK_MANAGER, "web-author@example.ru"))
    tokens = {"csrf": viewer.csrf("/bank/applications")}

    page = viewer.client.get("/bank/policy").text
    assert created.label in page
    assert 'name="auto_approve_from"' not in page
    assert 'action="/bank/policy' not in page
    for path in (
        "/bank/policy",
        f"/bank/policy/{created.id}/activate",
        f"/bank/policy/{created.id}/discard",
        "/bank/policy/restore/decision-1",
    ):
        assert viewer.client.post(path, data=tokens).status_code == 403
    assert world.tables.policies[0].status is PolicyStatus.DRAFT


@pytest.mark.parametrize("value", ["0", "101", "abc"])
def test_req_fun_022_web_invalid_threshold_does_not_create_draft(world: World, value: str) -> None:
    manager = staff_browser(world, UserRole.RISK_MANAGER, "web-author@example.ru")

    response = manager.post(
        "/bank/policy",
        "/bank/policy",
        auto_approve_from=value,
        auto_reject_below="35",
        reject_delinquencies="3",
        auto_payment_share="30",
        note=NOTE,
    )

    assert response.status_code == 400
    assert world.tables.policies == []
    assert 'role="alert"' in response.text or 'class="error"' in response.text


def test_req_fun_022_web_risk_manager_creates_and_other_activates_with_second_key(
    world: World,
) -> None:
    first = staff_browser(world, UserRole.RISK_MANAGER, "web-first@example.ru")
    second = staff_browser(world, UserRole.RISK_MANAGER, "web-second@example.ru")
    response = first.post(
        "/bank/policy",
        "/bank/policy",
        auto_approve_from="100",
        auto_reject_below="35",
        reject_delinquencies="3",
        auto_payment_share="30",
        note=NOTE,
    )
    assert response.status_code == 303
    created = world.tables.policies[0]
    page = first.client.get("/bank/policy").text
    assert "двух ключей" in page
    assert f'action="/bank/policy/{created.id}/activate"' not in page

    activated = second.post(f"/bank/policy/{created.id}/activate", "/bank/policy")

    assert activated.status_code == 303
    assert world.tables.policies[0].status is PolicyStatus.ACTIVE


def test_req_fun_022_risk_manager_home_and_menu_are_policy_and_journal(world: World) -> None:
    manager = staff_browser(world, UserRole.RISK_MANAGER, "menu-risk@example.ru")

    response = manager.client.get("/bank/policy")
    nav = re.search(r'<nav class="bottom-nav".*?</nav>', response.text, re.S)

    assert nav is not None
    assert re.findall(r"</svg>([^<]+)</a>", nav.group(0)) == ["Политика", "Журнал"]
    assert "Риск-менеджер" in response.text
    assert manager.client.get("/bank/applications").status_code == 403
    assert manager.client.get("/bank/audit").status_code == 200


@pytest.mark.parametrize("enabled", [True, False])
def test_req_dmo_004_demo_login_shows_risk_managers_only_in_demo_mode(*, enabled: bool) -> None:
    world = World(ops=OpsConfig(demo_tools=enabled))
    browser = Browser(world)

    page = browser.client.get("/login").text

    assert ("risk@example.ru" in page) is enabled
    assert ("risk2@example.ru" in page) is enabled
    if enabled:
        assert "Второй риск-менеджер (второй ключ)" in page


def test_req_dmo_004_seeded_risk_manager_can_log_in(world: World) -> None:
    ensure_demo_users(world.rt)
    browser = Browser(world)

    response = browser.login("risk@example.ru", DEMO_PASSWORD)

    assert response.status_code == 303
    assert browser.client.get("/bank/policy").status_code == 200
