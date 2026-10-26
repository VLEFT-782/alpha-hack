"""Второе мнение для специалиста: docs/features/second-opinion/spec.md (REQ-FUN-017, REQ-FUN-020,
REQ-FUN-021, REQ-FUN-024, REQ-DMO-004).

Модульные тесты собирают заявки вручную с нужным снимком фактов; веб-тесты и тесты аудита
кладут решённые копии настоящей заявки прямо в таблицы заглушки хранилища.
"""

import math
import re
import socket
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TypedDict, Unpack
from uuid import UUID

import pytest
from browser import Browser
from test_ai_connector import FakeAiModel
from test_guided_web import client_page, two_waiting
from world import World

from app.application.review import (
    BankCard,
    RawDecision,
    decide_application,
    get_bank_card,
    parse_officer_decision,
    take_application,
)
from app.domain.audit import AuditAction, AuditEvent
from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus, SnapshotEntry, Terms
from app.domain.dossier import User, UserRole
from app.domain.facts import HISTORY_NONE, HISTORY_PRESENT, FactCode, FactValue, SourceKind, Trust
from app.domain.identity import parse_email
from app.domain.money import Money, TermMonths
from app.logic.formatting import format_money
from app.logic.opinion import (
    Advice,
    Features,
    Opinion,
    Outcome,
    distance,
    features_of,
    outcome_of,
    second_opinion,
)

NOW = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
TARGET = 0
POINTS = 50
OFFICER = "officer@example.ru"
FIRST_CLIENT = "client0@example.ru"
CARD = "/bank/applications/{}"
BLOCK = "Второе мнение"
NOT_BINDING = "Совет не обязателен"
FEW = "Похожих заявок мало"
MIXED = "решались по-разному"
DECISIONS = (AuditAction.APPROVED, AuditAction.REJECTED, AuditAction.COUNTER_OFFERED)
LINK = re.compile(r'href="/bank/applications/([0-9a-f-]{36})"')


# --- помощники: заявки, собранные вручную ---------------------------------------------


@value_object
class Profile:
    """Факты снимка заявки: что сказал клиент и что показало бюро."""

    revenue: int = 24_000_000
    previous: int | None = None
    tax_debt: bool = False
    declared: int = 20_000
    history: bool = True
    bureau_payments: int = 20_000
    delinquencies: int = 0


def money(amount: int | Decimal) -> Money:
    return Money(amount=Decimal(amount))


def entry(
    code: FactCode, value: FactValue, source: SourceKind = SourceKind.CLIENT
) -> SnapshotEntry:
    trust = Trust.DECLARED if source is SourceKind.CLIENT else Trust.VERIFIED
    return SnapshotEntry(code=code, value=value, source=source, trust=trust, obtained_at=NOW)


def snapshot(profile: Profile) -> tuple[SnapshotEntry, ...]:
    entries = [
        entry(FactCode.LEGAL_NAME, 'ООО "Ромашка"', SourceKind.REGISTRY),
        entry(FactCode.REVENUE_12M, str(profile.revenue)),
        entry(FactCode.HAS_TAX_DEBT, profile.tax_debt),
        entry(FactCode.DECLARED_MONTHLY_PAYMENTS, str(profile.declared)),
    ]
    if profile.previous is not None:
        entries.append(entry(FactCode.REVENUE_PREVIOUS_12M, str(profile.previous)))
    if profile.history:
        entries += [
            entry(FactCode.BUREAU_HISTORY, HISTORY_PRESENT, SourceKind.BUREAU),
            entry(FactCode.BUREAU_SCORE, 780, SourceKind.BUREAU),
            entry(FactCode.BUREAU_DELINQUENCIES_12M, profile.delinquencies, SourceKind.BUREAU),
            entry(
                FactCode.BUREAU_MONTHLY_PAYMENTS, str(profile.bureau_payments), SourceKind.BUREAU
            ),
        ]
    else:
        entries.append(entry(FactCode.BUREAU_HISTORY, HISTORY_NONE, SourceKind.BUREAU))
    return tuple(entries)


def offer() -> Terms:
    return Terms(
        amount=money(600_000),
        term=TermMonths(value=24),
        annual_rate=Decimal(20),
        monthly_payment=money(30_000),
    )


def application(
    number: int,
    *,
    status: ApplicationStatus = ApplicationStatus.MANUAL_REVIEW,
    points: int = POINTS,
    profile: Profile | None = None,
    payment: int = 50_000,
) -> Application:
    return Application(
        id=UUID(int=number),
        company_id=UUID(int=number + 10_000),
        created_by=UUID(int=99_999),
        product_code="working-capital",
        amount=money(1_000_000),
        term=TermMonths(value=24),
        annual_rate=Decimal(20),
        monthly_payment=money(payment),
        risk_points=points,
        risk_reasons=(),
        snapshot=snapshot(profile or Profile()),
        status=status,
        request_key=f"key-{number}",
        created_at=NOW,
        updated_at=NOW,
        offer=offer() if status is ApplicationStatus.COUNTER_OFFER else None,
    )


def decided(
    *statuses: ApplicationStatus,
    start: int = 1,
    points: int = POINTS,
    profile: Profile | None = None,
) -> tuple[Application, ...]:
    return tuple(
        application(start + index, status=status, points=points, profile=profile)
        for index, status in enumerate(statuses)
    )


def target(profile: Profile | None = None) -> Application:
    return application(TARGET, profile=profile)


APPROVED = ApplicationStatus.APPROVED
REJECTED = ApplicationStatus.REJECTED
COUNTER = ApplicationStatus.COUNTER_OFFER


class FeatureChanges(TypedDict, total=False):
    risk_points: int
    monthly_revenue: Decimal
    payment_share: Decimal
    debt_load: Decimal
    delinquencies: int
    has_history: bool


def features(**changes: Unpack[FeatureChanges]) -> Features:
    base = Features(
        risk_points=POINTS,
        monthly_revenue=Decimal(2_000_000),
        payment_share=Decimal("0.025"),
        debt_load=Decimal("0.01"),
        delinquencies=0,
        has_history=True,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


# --- исходы ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (ApplicationStatus.APPROVED, Outcome.APPROVED),
        (ApplicationStatus.SIGNED, Outcome.APPROVED),
        (ApplicationStatus.DISBURSED, Outcome.APPROVED),
        (ApplicationStatus.REJECTED, Outcome.REJECTED),
        (ApplicationStatus.COUNTER_OFFER, Outcome.COUNTER),
        (ApplicationStatus.WITHDRAWN, None),
        (ApplicationStatus.IN_PROCESSING, None),
        (ApplicationStatus.MANUAL_REVIEW, None),
    ],
)
def test_outcome_of_status(status: ApplicationStatus, expected: Outcome | None) -> None:
    # REQ-FUN-021: «одобрено» — одобрена, подписана, выдана; отозванные и нерешённые не исходы.
    assert outcome_of(status) == expected


# --- признаки и расстояние ---------------------------------------------------------------


def test_features_come_from_the_snapshot_and_bureau_payments_win() -> None:
    # REQ-FUN-021: признаки берутся из снимка заявки; платежи бюро надёжнее слов клиента.
    profile = Profile(declared=20_000, bureau_payments=100_000, delinquencies=2)
    found = features_of(application(1, points=64, profile=profile, payment=50_000))
    assert found == Features(
        risk_points=64,
        monthly_revenue=Decimal(2_000_000),
        payment_share=Decimal("0.025"),
        debt_load=Decimal("0.05"),
        delinquencies=2,
        has_history=True,
    )


def test_features_use_declared_payments_without_bureau_history() -> None:
    # REQ-FUN-021: без кредитной истории нагрузка по словам клиента, просрочек нет.
    profile = Profile(history=False, declared=300_000)
    found = features_of(application(1, profile=profile, payment=50_000))
    assert found.debt_load == Decimal("0.15")
    assert found.delinquencies == 0
    assert found.has_history is False


def test_payment_share_is_zero_without_revenue() -> None:
    # REQ-FUN-021: граница — выручки нет, доля платежа 0 вместо деления на ноль.
    found = features_of(application(1, profile=Profile(revenue=0)))
    assert found.monthly_revenue == 0
    assert found.payment_share == 0


def test_identical_features_are_at_zero_distance() -> None:
    # REQ-FUN-021
    assert distance(features(), features()) == pytest.approx(0.0)


@pytest.mark.parametrize(
    "other",
    [
        features(risk_points=POINTS + 20),
        features(monthly_revenue=Decimal(4_000_000)),
        features(monthly_revenue=Decimal(1_000_000)),
        features(payment_share=Decimal("0.175")),
        features(debt_load=Decimal("0.21")),
        features(delinquencies=2),
        features(has_history=False),
        features(monthly_revenue=Decimal(0)),
    ],
    ids=[
        "points",
        "revenue-twice",
        "revenue-half",
        "share",
        "load",
        "delinquencies",
        "history",
        "zero-revenue",
    ],
)
def test_each_feature_at_its_unit_difference_adds_one(other: Features) -> None:
    # REQ-FUN-021: веса — 20 баллов, вдвое по выручке, 0,15 доли, 0,2 нагрузки, 2 просрочки,
    # наличие истории; выручка 0 у одной из заявок — слагаемое 1.
    assert distance(features(), other) == pytest.approx(1.0)
    assert distance(other, features()) == pytest.approx(1.0)


def test_distance_sums_the_terms() -> None:
    # REQ-FUN-021: 10 баллов (0,5) + выручка вдвое (1) + одна просрочка (0,5) = 2.
    other = features(risk_points=POINTS + 10, monthly_revenue=Decimal(4_000_000), delinquencies=1)
    assert distance(features(), other) == pytest.approx(2.0)


def test_revenue_term_is_logarithmic() -> None:
    # REQ-FUN-021: 1 и 2 млн так же далеки, как 10 и 20 млн.
    small = distance(
        features(monthly_revenue=Decimal(1_000_000)), features(monthly_revenue=Decimal(2_000_000))
    )
    large = distance(
        features(monthly_revenue=Decimal(10_000_000)),
        features(monthly_revenue=Decimal(20_000_000)),
    )
    assert small == pytest.approx(large)
    triple = distance(features(), features(monthly_revenue=Decimal(6_000_000)))
    assert triple == pytest.approx(math.log(3) / math.log(2))


# --- отбор похожих ---------------------------------------------------------------------


def test_counts_similar_by_outcome_without_withdrawn_open_and_itself() -> None:
    # REQ-FUN-021: отозванные, нерешённые и сама заявка не считаются.
    found = decided(
        APPROVED,
        ApplicationStatus.SIGNED,
        ApplicationStatus.DISBURSED,
        APPROVED,
        REJECTED,
        COUNTER,
        ApplicationStatus.WITHDRAWN,
        ApplicationStatus.IN_PROCESSING,
        ApplicationStatus.MANUAL_REVIEW,
    )
    itself = application(TARGET, status=APPROVED)
    opinion = second_opinion(target(), (*found, itself))
    assert (opinion.similar, opinion.approved, opinion.rejected, opinion.countered) == (6, 4, 1, 1)
    excluded = {UUID(int=TARGET), *(a.id for a in found[6:])}
    assert not excluded & {n.application.id for n in opinion.nearest}


def test_nearest_are_at_most_five_sorted_by_distance() -> None:
    # REQ-FUN-021, REQ-DMO-004: до 5 ближайших по возрастанию расстояния.
    found = tuple(
        application(10 + shift, status=APPROVED, points=POINTS + shift)
        for shift in (6, 3, 0, 5, 1, 4, 2)
    )
    opinion = second_opinion(target(), found)
    assert [n.application.id for n in opinion.nearest] == [UUID(int=10 + s) for s in range(5)]
    assert [n.distance for n in opinion.nearest] == pytest.approx([0.0, 0.05, 0.1, 0.15, 0.2])
    assert all(n.outcome is Outcome.APPROVED for n in opinion.nearest)


def test_neighbour_distance_matches_distance_of_features() -> None:
    # REQ-FUN-021
    other = application(1, status=REJECTED, points=62, profile=Profile(revenue=30_000_000))
    opinion = second_opinion(target(), (other,))
    expected = distance(features_of(target()), features_of(other))
    assert [(n.application.id, n.outcome) for n in opinion.nearest] == [
        (other.id, Outcome.REJECTED)
    ]
    assert opinion.nearest[0].distance == pytest.approx(expected)


def test_only_twenty_nearest_are_counted() -> None:
    # REQ-FUN-021: из похожих берутся 20 ближайших, а не первые по порядку.
    farther = decided(*(REJECTED,) * 5, start=1, points=POINTS + 10)
    closer = decided(*(APPROVED,) * 22, start=100)
    opinion = second_opinion(target(), (*farther, *closer))
    assert (opinion.similar, opinion.approved, opinion.rejected) == (20, 20, 0)


def test_distance_of_exactly_two_is_similar() -> None:
    # REQ-FUN-021: граница — расстояние 2 ещё похоже (40 баллов разницы).
    opinion = second_opinion(target(), decided(APPROVED, points=POINTS + 40))
    assert opinion.similar == 1


def test_distance_above_two_is_not_similar() -> None:
    # REQ-FUN-021: признаки далеки (41 балл разницы, расстояние 2,05) — заявка не похожа.
    opinion = second_opinion(target(), decided(*(APPROVED,) * 6, points=POINTS + 41))
    assert (opinion.similar, opinion.nearest, opinion.advice) == (0, (), None)
    assert f"{FEW} (0)" in opinion.basis


# --- совет -----------------------------------------------------------------------------


def test_few_similar_give_no_advice() -> None:
    # REQ-FUN-021: похожих меньше 5 и противоречий нет — совета нет.
    opinion = second_opinion(target(), decided(*(APPROVED,) * 4))
    assert (opinion.advice, opinion.confidence) == (None, None)
    assert f"{FEW} (4)" in opinion.basis


def test_five_similar_are_enough_for_advice() -> None:
    # REQ-FUN-021: граница — 5 похожих уже дают совет.
    opinion = second_opinion(target(), decided(*(APPROVED,) * 5))
    assert (opinion.advice, opinion.confidence) == (Advice.APPROVE, 100)
    assert "Так решено в 5 из 5 похожих заявок" in opinion.basis


@pytest.mark.parametrize(
    ("statuses", "advice", "confidence", "basis"),
    [
        ((APPROVED,) * 3 + (REJECTED,) * 2, Advice.APPROVE, 60, "Так решено в 3 из 5"),
        ((REJECTED,) * 4 + (APPROVED,), Advice.REJECT, 80, "Так решено в 4 из 5"),
        ((COUNTER,) * 3 + (REJECTED, APPROVED), Advice.COUNTER, 60, "Так решено в 3 из 5"),
    ],
    ids=["approve", "reject", "counter"],
)
def test_outcome_with_at_least_sixty_percent_is_advised(
    statuses: tuple[ApplicationStatus, ...], advice: Advice, confidence: int, basis: str
) -> None:
    # REQ-FUN-021, REQ-DMO-004: исход с долей не меньше 60% — совет, уверенность и основание.
    opinion = second_opinion(target(), decided(*statuses))
    assert (opinion.advice, opinion.confidence) == (advice, confidence)
    assert f"{basis} похожих заявок" in opinion.basis
    assert opinion.contradictions == ()


def test_confidence_is_the_share_in_whole_percent() -> None:
    # REQ-FUN-021: 4 из 6 — 66 или 67% в зависимости от округления.
    opinion = second_opinion(target(), decided(*(APPROVED,) * 4, *(REJECTED,) * 2))
    assert opinion.advice is Advice.APPROVE
    assert opinion.confidence in {66, 67}
    assert "Так решено в 4 из 6 похожих заявок" in opinion.basis


@pytest.mark.parametrize(
    "statuses",
    [
        (APPROVED, APPROVED, REJECTED, REJECTED, COUNTER),
        (*(APPROVED,) * 4, *(REJECTED,) * 3),
    ],
    ids=["forty-forty-twenty", "fifty-seven"],
)
def test_no_outcome_with_sixty_percent_means_mixed(statuses: tuple[ApplicationStatus, ...]) -> None:
    # REQ-FUN-021: ни один исход не набрал 60% (граница — 4 из 7, 57%) — совета нет.
    opinion = second_opinion(target(), decided(*statuses))
    assert (opinion.advice, opinion.confidence) == (None, None)
    assert f"Похожие заявки {MIXED}" in opinion.basis


# --- противоречия и сигналы ---------------------------------------------------------------


def no_loans_text(bureau: int) -> str:
    payments = format_money(money(bureau))
    return f"Клиент указал, что кредитов нет, а бюро показывает платежи {payments} в месяц"


def mismatch_text(declared: int, bureau: int) -> str:
    said, shown = format_money(money(declared)), format_money(money(bureau))
    return f"Платежи по словам клиента {said}, по данным бюро {shown}"


def opinion_for(profile: Profile) -> Opinion:
    """Заявка и пять одобренных похожих с теми же фактами: без противоречий совет «одобрить»."""
    return second_opinion(target(profile), decided(*(APPROVED,) * 5, profile=profile))


def test_no_loans_declared_but_bureau_shows_payments_asks_for_documents() -> None:
    # REQ-FUN-021: противоречие важнее похожих — совет «Запросить документы».
    opinion = opinion_for(Profile(declared=0, bureau_payments=30_000))
    assert opinion.contradictions == (no_loans_text(30_000),)
    assert opinion.advice is Advice.DOCUMENTS
    assert opinion.basis == no_loans_text(30_000)


def test_documents_are_asked_even_with_few_similar() -> None:
    # REQ-FUN-021: противоречие проверяется раньше числа похожих.
    opinion = second_opinion(target(Profile(declared=0, bureau_payments=30_000)), ())
    assert opinion.advice is Advice.DOCUMENTS
    assert opinion.basis == no_loans_text(30_000)


@pytest.mark.parametrize(
    "profile",
    [
        Profile(declared=0, bureau_payments=0),
        Profile(declared=0, history=False),
    ],
    ids=["bureau-zero", "no-history"],
)
def test_no_loans_and_no_bureau_payments_is_not_a_contradiction(profile: Profile) -> None:
    # REQ-FUN-021: клиент сказал «нет», бюро платежей не показывает — противоречия нет.
    opinion = opinion_for(profile)
    assert opinion.contradictions == ()
    assert opinion.advice is Advice.APPROVE


@pytest.mark.parametrize(
    ("declared", "bureau"),
    [(100_000, 150_000), (150_000, 100_000), (100_000, 140_000)],
    ids=["bureau-higher", "declared-higher", "forty-percent"],
)
def test_payments_differing_more_than_a_quarter_are_a_contradiction(
    declared: int, bureau: int
) -> None:
    # REQ-FUN-021: заявленные и платежи бюро расходятся больше чем на 25%.
    opinion = opinion_for(Profile(declared=declared, bureau_payments=bureau))
    assert opinion.contradictions == (mismatch_text(declared, bureau),)
    assert opinion.advice is Advice.DOCUMENTS
    assert opinion.basis == mismatch_text(declared, bureau)


@pytest.mark.parametrize(
    ("declared", "bureau"),
    [(100_000, 100_000), (100_000, 110_000), (100_000, 120_000), (120_000, 100_000)],
    ids=["equal", "ten-percent", "twenty-percent", "declared-higher"],
)
def test_payments_differing_less_than_a_quarter_are_not_a_contradiction(
    declared: int, bureau: int
) -> None:
    # REQ-FUN-021: граница — расхождение до 20% противоречием не считается.
    opinion = opinion_for(Profile(declared=declared, bureau_payments=bureau))
    assert opinion.contradictions == ()
    assert opinion.advice is Advice.APPROVE


def test_declared_payments_without_bureau_payments_are_not_a_mismatch() -> None:
    # REQ-FUN-021: расхождение считается, только если оба платежа больше нуля.
    opinion = opinion_for(Profile(declared=50_000, bureau_payments=0))
    assert opinion.contradictions == ()


@pytest.mark.parametrize(
    ("revenue", "previous", "percent"),
    [(24_000_000, 40_000_000, 40), (27_600_000, 40_000_000, 31)],
    ids=["forty", "thirty-one"],
)
def test_revenue_drop_above_thirty_percent_is_a_signal_not_a_contradiction(
    revenue: int, previous: int, percent: int
) -> None:
    # REQ-FUN-021: падение выручки — сигнал; совет по нему не меняется на «Запросить документы».
    opinion = opinion_for(Profile(revenue=revenue, previous=previous))
    assert opinion.signals == (f"Выручка упала на {percent}% за год",)
    assert opinion.contradictions == ()
    assert opinion.advice is Advice.APPROVE


def test_revenue_drop_percent_is_whole() -> None:
    # REQ-FUN-021: 24 из 36 млн — падение на 33,3%, показывается целым.
    opinion = opinion_for(Profile(revenue=24_000_000, previous=36_000_000))
    assert opinion.signals == ("Выручка упала на 33% за год",)


@pytest.mark.parametrize(
    ("revenue", "previous"),
    [
        (24_000_000, None),
        (24_000_000, 20_000_000),
        (24_000_000, 30_000_000),
        (23_800_000, 34_000_000),
    ],
    ids=["unknown", "growth", "twenty-percent", "thirty-percent"],
)
def test_revenue_drop_up_to_thirty_percent_is_no_signal(revenue: int, previous: int | None) -> None:
    # REQ-FUN-021: граница — ровно 30% (23,8 из 34 млн) ещё не сигнал.
    opinion = opinion_for(Profile(revenue=revenue, previous=previous))
    assert opinion.signals == ()


def test_tax_debt_is_a_signal_not_a_contradiction() -> None:
    # REQ-FUN-021: налоговая задолженность — сигнал, совет по похожим не меняется.
    opinion = opinion_for(Profile(tax_debt=True))
    assert opinion.signals == ("Клиент указал задолженность по налогам",)
    assert opinion.contradictions == ()
    assert opinion.advice is Advice.APPROVE


def test_both_signals_are_listed_without_changing_advice() -> None:
    # REQ-FUN-021
    opinion = opinion_for(Profile(previous=40_000_000, tax_debt=True))
    assert set(opinion.signals) == {
        "Выручка упала на 40% за год",
        "Клиент указал задолженность по налогам",
    }
    assert opinion.advice is Advice.APPROVE


def test_clean_profile_has_neither_contradictions_nor_signals() -> None:
    # REQ-FUN-021
    opinion = opinion_for(Profile())
    assert (opinion.contradictions, opinion.signals) == ((), ())


# --- помощники: настоящая заявка у специалиста ---------------------------------------------


def waiting(world: World) -> Application:
    """Заявка без кредитной истории ждёт специалиста; вторая такая же заявка тоже ждёт."""
    first, _second = two_waiting(world)
    found = world.application(first)
    assert found.status is ApplicationStatus.MANUAL_REVIEW
    return found


def add_decided(
    world: World,
    source: Application,
    *statuses: ApplicationStatus,
    points: int | None = None,
) -> list[UUID]:
    """Решённые копии заявки с тем же снимком кладутся прямо в таблицу хранилища."""
    ids = []
    for index, status in enumerate(statuses):
        copy = replace(
            source,
            id=UUID(int=50_000 + index),
            request_key=f"decided-{index}",
            status=status,
            assignee_id=None,
            risk_points=source.risk_points if points is None else points,
            offer=offer() if status is COUNTER else None,
        )
        world.tables.applications.append(copy)
        ids.append(copy.id)
    return ids


def far_points(source: Application) -> int:
    return 100 if source.risk_points < POINTS else 0


def documents_needed(world: World, source: Application) -> Application:
    """Снимок заявки меняется: клиент сказал, что кредитов нет, а бюро показывает платежи."""
    replaced = {
        FactCode.DECLARED_MONTHLY_PAYMENTS: entry(FactCode.DECLARED_MONTHLY_PAYMENTS, "0"),
        FactCode.BUREAU_HISTORY: entry(FactCode.BUREAU_HISTORY, HISTORY_PRESENT, SourceKind.BUREAU),
        FactCode.BUREAU_DELINQUENCIES_12M: entry(
            FactCode.BUREAU_DELINQUENCIES_12M, 0, SourceKind.BUREAU
        ),
        FactCode.BUREAU_MONTHLY_PAYMENTS: entry(
            FactCode.BUREAU_MONTHLY_PAYMENTS, "30000", SourceKind.BUREAU
        ),
    }
    kept = tuple(e for e in source.snapshot if e.code not in replaced)
    changed = replace(source, snapshot=kept + tuple(replaced.values()))
    world.tables.applications = [
        changed if a.id == source.id else a for a in world.tables.applications
    ]
    return changed


def officer_user(world: World) -> User:
    """Кредитный специалист: заводится один раз на мир."""
    with world.storage.transaction() as repos:
        found = repos.users.find_by_email(parse_email(OFFICER))
    return found if found is not None else world.staff(UserRole.CREDIT_OFFICER, OFFICER)


def officer_browser(world: World) -> Browser:
    officer_user(world)
    browser = Browser(world)
    assert browser.login(OFFICER).status_code == 303
    return browser


def officer_card(world: World, application_id: UUID) -> BankCard:
    card = get_bank_card(world.rt, officer_user(world), application_id)
    assert isinstance(card, BankCard)
    return card


def card_page(world: World, application_id: UUID) -> str:
    page: str = officer_browser(world).client.get(CARD.format(application_id)).text
    return page


def decision_event(world: World, application_id: UUID) -> AuditEvent:
    found = [
        e
        for e in world.tables.audit
        if e.application_id == application_id and e.action in DECISIONS
    ]
    assert len(found) == 1
    return found[0]


def decide(world: World, application_id: UUID, outcome: str) -> str:
    """Специалист берёт заявку и решает; возвращается описание записи аудита о решении."""
    officer = officer_user(world)
    take_application(world.rt, officer, application_id)
    counter = outcome == "counter"
    raw = RawDecision(
        outcome=outcome,
        note="Решение специалиста",
        amount="600000" if counter else "",
        term="24" if counter else "",
    )
    decide_application(world.rt, officer, application_id, parse_officer_decision(raw))
    assert world.application(application_id).status is not ApplicationStatus.MANUAL_REVIEW
    return decision_event(world, application_id).summary


# --- карточка специалиста -------------------------------------------------------------------


def test_waiting_application_card_shows_second_opinion() -> None:
    # REQ-FUN-017: заявка ждёт специалиста — на карточке блок «Второе мнение».
    world = World()
    waiting_one = waiting(world)
    page = card_page(world, waiting_one.id)
    assert BLOCK in page
    assert NOT_BINDING in page
    assert FEW in page


def test_waiting_application_bank_card_has_an_opinion() -> None:
    # REQ-FUN-017: у карточки заявки на рассмотрении есть второе мнение.
    world = World()
    waiting_one = waiting(world)
    card = officer_card(world, waiting_one.id)
    assert isinstance(card.opinion, Opinion)
    assert card.opinion.similar == 0


def test_card_after_officer_decision_has_no_second_opinion() -> None:
    # REQ-FUN-017: решение уже принято — блока нет.
    world = World()
    waiting_one = waiting(world)
    officer = officer_browser(world)
    card = CARD.format(waiting_one.id)
    assert officer.post(f"{card}/take", card).status_code == 303
    decided_now = officer.post(
        f"{card}/decision", card, outcome="approve", amount="", term="", note="Подходит"
    )
    assert decided_now.status_code == 303
    assert world.application(waiting_one.id).status is ApplicationStatus.APPROVED
    assert BLOCK not in officer.client.get(card).text


def test_bank_card_of_decided_application_has_no_opinion() -> None:
    # REQ-FUN-017: у решённой заявки второго мнения нет.
    world = World()
    waiting_one = waiting(world)
    decide(world, waiting_one.id, "reject")
    assert officer_card(world, waiting_one.id).opinion is None


def test_client_does_not_see_second_opinion() -> None:
    # REQ-FUN-017: это инструмент специалиста, клиент блок не видит.
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, *(APPROVED,) * 5)
    page = client_page(world, waiting_one.id, FIRST_CLIENT)
    assert BLOCK not in page
    assert NOT_BINDING not in page
    assert "Одобрить" not in page


def test_card_counts_similar_and_links_five_nearest() -> None:
    # REQ-FUN-021, REQ-DMO-004: число похожих по исходам и до 5 ближайших со ссылками;
    # отозванная и сама заявка не считаются.
    world = World()
    waiting_one = waiting(world)
    ids = add_decided(world, waiting_one, *(APPROVED,) * 5, REJECTED, ApplicationStatus.WITHDRAWN)
    page = card_page(world, waiting_one.id)
    assert "Из 6 похожих заявок" in page
    assert "Одобрить" in page
    assert "Так решено в 5 из 6 похожих заявок" in page
    linked = {UUID(found) for found in LINK.findall(page)}
    assert len(linked & set(ids[:6])) == 5
    assert str(ids[6]) not in page


def test_bank_card_opinion_counts_by_outcome() -> None:
    # REQ-FUN-021
    world = World()
    waiting_one = waiting(world)
    ids = add_decided(
        world, waiting_one, *(APPROVED,) * 3, REJECTED, COUNTER, ApplicationStatus.WITHDRAWN
    )
    opinion = officer_card(world, waiting_one.id).opinion
    assert opinion is not None
    assert (opinion.similar, opinion.approved, opinion.rejected, opinion.countered) == (5, 3, 1, 1)
    nearest = {n.application.id for n in opinion.nearest}
    assert not nearest & {ids[5], waiting_one.id}


def test_card_ignores_far_applications() -> None:
    # REQ-FUN-021: расстояние больше 2 — заявки похожими не считаются.
    world = World()
    waiting_one = waiting(world)
    ids = add_decided(world, waiting_one, *(APPROVED,) * 6, points=far_points(waiting_one))
    page = card_page(world, waiting_one.id)
    assert FEW in page
    assert not set(ids) & {UUID(found) for found in LINK.findall(page)}


@pytest.mark.parametrize(
    ("statuses", "advice"),
    [
        ((REJECTED,) * 5, "Отказать"),
        ((COUNTER,) * 5, "Предложить другие условия"),
    ],
    ids=["reject", "counter"],
)
def test_card_shows_the_advice(statuses: tuple[ApplicationStatus, ...], advice: str) -> None:
    # REQ-FUN-021: совет по исходу похожих и пометка «Совет не обязателен».
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, *statuses)
    page = card_page(world, waiting_one.id)
    assert advice in page
    assert "Так решено в 5 из 5 похожих заявок" in page
    assert NOT_BINDING in page


def test_card_shows_mixed_outcomes() -> None:
    # REQ-FUN-021: ни один исход не набрал 60%.
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, APPROVED, APPROVED, REJECTED, REJECTED, COUNTER)
    page = card_page(world, waiting_one.id)
    assert MIXED in page
    assert FEW not in page


def test_card_asks_for_documents_on_a_contradiction() -> None:
    # REQ-FUN-021: клиент сказал, что кредитов нет, а бюро показывает платежи.
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, *(APPROVED,) * 5)
    documents_needed(world, waiting_one)
    page = card_page(world, waiting_one.id).replace("&nbsp;", " ")
    assert "Запросить документы" in page
    assert no_loans_text(30_000) in page


# --- журнал аудита ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statuses", "outcome", "start", "verdict"),
    [
        ((APPROVED,) * 5, "approve", "Специалист одобрил заявку", "одобрить, совпало"),
        ((APPROVED,) * 5, "reject", "Специалист отказал", "одобрить, не совпало"),
        ((REJECTED,) * 5, "reject", "Специалист отказал", "отказать, совпало"),
        ((REJECTED,) * 5, "approve", "Специалист одобрил заявку", "отказать, не совпало"),
        (
            (COUNTER,) * 5,
            "counter",
            "Специалист предложил другие условия",
            "предложить другие условия, совпало",
        ),
        (
            (COUNTER,) * 5,
            "approve",
            "Специалист одобрил заявку",
            "предложить другие условия, не совпало",
        ),
    ],
    ids=[
        "approve-match",
        "approve-differs",
        "reject-match",
        "reject-differs",
        "counter-match",
        "counter-differs",
    ],
)
def test_audit_records_whether_decision_matched_the_advice(
    statuses: tuple[ApplicationStatus, ...], outcome: str, start: str, verdict: str
) -> None:
    # REQ-FUN-020: к описанию записи о решении добавляется, совпало ли оно с советом.
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, *statuses)
    summary = decide(world, waiting_one.id, outcome)
    assert summary.startswith(start)
    assert f"второе мнение: {verdict}" in summary
    if verdict.endswith(", совпало"):
        assert "не совпало" not in summary


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [("approve", "Специалист одобрил заявку"), ("reject", "Специалист отказал")],
)
def test_audit_summary_is_unchanged_without_advice(outcome: str, expected: str) -> None:
    # REQ-FUN-020: похожих мало, совета нет — описание прежнее.
    world = World()
    waiting_one = waiting(world)
    assert decide(world, waiting_one.id, outcome) == expected


def test_audit_summary_is_unchanged_for_mixed_outcomes() -> None:
    # REQ-FUN-020: похожие решались по-разному, совета нет.
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, APPROVED, APPROVED, REJECTED, REJECTED, COUNTER)
    assert decide(world, waiting_one.id, "approve") == "Специалист одобрил заявку"


def test_audit_summary_is_unchanged_when_documents_were_advised() -> None:
    # REQ-FUN-020: совет «Запросить документы» не исход, совпадение не пишется.
    world = World()
    waiting_one = waiting(world)
    add_decided(world, waiting_one, *(APPROVED,) * 5)
    documents_needed(world, waiting_one)
    assert decide(world, waiting_one.id, "approve") == "Специалист одобрил заявку"


# --- ничего не меняется, сети нет -------------------------------------------------------------


class FakeNoNetwork:
    """Любая попытка открыть соединение — ошибка теста."""

    def __init__(self) -> None:
        self.attempts: list[object] = []

    def connect(self, _socket: socket.socket, address: object) -> None:
        self.attempts.append(address)
        raise AssertionError(f"Второе мнение обратилось к сети: {address}")


def test_second_opinion_changes_no_data_and_uses_no_network_or_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # REQ-FUN-024: расчёт локальный — данные, источники и модель ИИ не тронуты.
    model = FakeAiModel()
    world = World(ai=model)
    waiting_one = waiting(world)
    add_decided(world, waiting_one, *(APPROVED,) * 5, REJECTED, COUNTER)
    officer = officer_user(world)
    calls = (world.bureau.calls, world.registry.calls)
    tables = world.tables
    before = (list(tables.facts), list(tables.applications), list(tables.audit))
    network = FakeNoNetwork()
    monkeypatch.setattr(socket.socket, "connect", network.connect)
    card = get_bank_card(world.rt, officer, waiting_one.id)
    assert isinstance(card, BankCard)
    assert card.opinion is not None
    assert card.opinion.similar == 7
    after = (list(tables.facts), list(tables.applications), list(tables.audit))
    assert after == before
    assert (world.bureau.calls, world.registry.calls) == calls
    assert model.asked == []
    assert network.attempts == []


def test_second_opinion_is_the_same_for_the_same_data() -> None:
    # REQ-DMO-004: расчёт воспроизводим — одни данные, одно мнение.
    found = decided(*(APPROVED,) * 3, REJECTED, COUNTER, ApplicationStatus.SIGNED)
    assert second_opinion(target(), found) == second_opinion(target(), found)
