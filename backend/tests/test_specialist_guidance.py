"""Рабочее место специалиста в проводнике: норма рассмотрения, как получено решение,
воспроизведение, метка решения (guided-experience, раздел 8)."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from itertools import product as combinations
from uuid import UUID

import pytest
from browser import Browser
from test_bank_web import staff_browser, submit
from test_guided_web import OFFICER, onboarded, two_waiting
from world import World

from app.application.lifecycle import Moved
from app.application.policy import PolicyDraft, activate_policy, create_policy_draft
from app.application.review import (
    RawDecision,
    decide_application,
    parse_officer_decision,
    take_application,
)
from app.catalog.products import load_products
from app.domain.audit import AuditAction
from app.domain.dossier import UserRole
from app.domain.money import Money, TermMonths
from app.domain.policy import BUILTIN_POLICY, PolicyVersion
from app.logic.decision import (
    RULES_VERSION,
    AutoOutcome,
    DecisionInput,
    FailMeans,
    RuleCheck,
    decide,
    explain,
    terms_for,
)

CARD = "/bank/applications/{}"


def outcome_from(checks: tuple[RuleCheck, ...]) -> AutoOutcome:
    if any(not c.passed and c.fail_means is FailMeans.REJECT for c in checks):
        return AutoOutcome.REJECT
    if any(not c.passed for c in checks):
        return AutoOutcome.MANUAL
    return AutoOutcome.APPROVE


@pytest.mark.parametrize(
    ("points", "delinquencies", "history", "amount"),
    list(combinations((20, 50, 90), (0, 3), (1, 0), (1_000_000, 4_000_000))),
)
def test_explained_rules_lead_to_the_same_outcome_as_the_decision(
    points: int, delinquencies: int, history: int, amount: int
) -> None:
    wc = next(p for p in load_products() if p.code == "working-capital")
    terms = terms_for(wc, points, Money(amount=Decimal(amount)), TermMonths(value=24))
    data = DecisionInput(
        product=wc,
        terms=terms,
        risk_points=points,
        monthly_revenue=Decimal(2_000_000),
        has_history=bool(history),
        delinquencies=delinquencies,
    )
    assert outcome_from(explain(data)) is decide(data).outcome


def auto_approved(world: World) -> tuple[Browser, UUID]:
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    world.decide_in_background()
    return browser, application


def test_auto_decision_records_the_rules_version() -> None:
    world = World()
    _browser, application = auto_approved(world)
    event = next(
        e
        for e in world.tables.audit
        if e.application_id == application and e.action is AuditAction.AUTO_DECISION
    )
    assert event.rules_version == RULES_VERSION


def test_card_explains_the_automatic_decision_rule_by_rule() -> None:
    world = World()
    _client, application = auto_approved(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    page = officer.client.get(CARD.format(application)).text
    assert "Как получено решение" in page
    assert RULES_VERSION in page
    assert page.count('class="rule-ok"') + page.count('class="rule-fail"') == 6
    assert "Решено системой" in page
    assert "Воспроизвести решение" in page


def test_replay_reports_a_match_with_the_recorded_decision() -> None:
    world = World()
    _client, application = auto_approved(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    page = CARD.format(application)
    result = officer.post(f"{page}/replay", page).text
    assert 'data-replay="match"' in result
    assert "Версия правил изменилась" not in result


def test_replay_preserves_recorded_decision_after_policy_version_changes() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company, amount="3000000")
    world.decide_in_background()
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    author = world.staff(UserRole.CREDIT_OFFICER, "policy-author@example.ru")
    reviewer = world.staff(UserRole.CREDIT_OFFICER, "policy-reviewer@example.ru")
    created = create_policy_draft(
        world.rt,
        author,
        PolicyDraft(
            params=replace(BUILTIN_POLICY, auto_payment_share=Decimal("0.05")),
            note="Строгая оценка",
        ),
    )
    assert isinstance(created, PolicyVersion)
    assert isinstance(activate_policy(world.rt, reviewer, created.id), PolicyVersion)
    page = CARD.format(application)
    result = officer.post(f"{page}/replay", page).text
    assert 'data-replay="match"' in result
    assert "Версия правил изменилась" in result
    assert "decision-1" in result
    assert created.label in result


def test_officer_decision_shows_the_officer_name_on_the_card() -> None:
    world = World()
    first, _second = two_waiting(world)
    officer_user = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer_user, first)
    raw = RawDecision(outcome="approve", note="Подходит", amount="", term="")
    assert isinstance(
        decide_application(world.rt, officer_user, first, parse_officer_decision(raw)), Moved
    )
    viewer = Browser(world)
    assert viewer.login(OFFICER).status_code == 303
    page = viewer.client.get(CARD.format(first)).text
    assert f"Решено: {officer_user.name.full}" in page
    assert "Решено системой" not in page


def test_manual_mode_has_no_rules_or_replay_and_refuses_replay() -> None:
    world = World(extended_process=False)
    first, _second = two_waiting(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "viewer@example.ru")
    page_url = CARD.format(first)
    page = officer.client.get(page_url).text
    assert "Как получено решение" in page
    assert "справка" in page
    assert 'class="rules"' not in page
    assert "Воспроизвести решение" not in page
    refused = officer.post(f"{page_url}/replay", page_url).text
    assert "расширенный режим" in refused


def test_queue_shows_waiting_time_and_counts_applications_over_the_norm() -> None:
    world = World()
    two_waiting(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "viewer@example.ru")
    fresh = officer.client.get("/bank/applications").text
    assert 'data-overdue="0"' in fresh
    assert "Ждёт" in fresh
    world.clock.advance(timedelta(minutes=31))
    late = officer.client.get("/bank/applications").text
    assert 'data-overdue="2"' in late
    assert late.count('class="overdue"') >= 2
    assert "дольше нормы" in late
