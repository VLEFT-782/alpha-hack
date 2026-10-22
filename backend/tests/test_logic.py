from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from app.catalog.products import load_products
from app.domain.credit import NeedRequest, Product, RiskGrade, Suitable, Unsuitable
from app.domain.facts import Fact, FactCode, FactDraft, FactValue, SourceKind, Trust
from app.domain.identity import parse_person_name
from app.domain.money import Money, TermMonths
from app.logic.formatting import format_money, format_percent
from app.logic.names import names_match
from app.logic.offers import annual_rate, evaluate_offer, monthly_payment
from app.logic.readiness import (
    BlockerKind,
    ConsentState,
    DossierState,
    SourceState,
    assess_readiness,
)
from app.logic.scoring import find_risk
from app.logic.snapshot import Snapshot, build_snapshot, to_fact

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
TODAY = date(2026, 10, 21)
COMPANY = UUID(int=7)
USER_NAME = parse_person_name("Иванова", "Анна", "Сергеевна")


def fact(
    code: FactCode,
    value: FactValue,
    source: SourceKind = SourceKind.CLIENT,
    trust: Trust = Trust.DECLARED,
    obtained_at: datetime = NOW,
) -> Fact:
    return Fact(
        id=UUID(int=abs(hash((code, str(value), obtained_at))) % 10**9),
        company_id=COMPANY,
        code=code,
        value=value,
        source=source,
        trust=trust,
        obtained_at=obtained_at,
    )


def with_ttl(source_fact: Fact, days: int) -> Fact:
    return replace(source_fact, expires_at=source_fact.obtained_at + timedelta(days=days))


def snapshot_of(*facts: Fact) -> Snapshot:
    return build_snapshot(facts, NOW)


def healthy() -> tuple[Fact, ...]:
    return (
        fact(FactCode.REVENUE_12M, "24000000"),
        fact(FactCode.REGISTRATION_DATE, "2018-03-01", SourceKind.REGISTRY, Trust.VERIFIED),
        fact(FactCode.BUREAU_HISTORY, "present", SourceKind.BUREAU, Trust.VERIFIED),
        fact(FactCode.BUREAU_SCORE, 780, SourceKind.BUREAU, Trust.VERIFIED),
        fact(FactCode.BUREAU_DELINQUENCIES_12M, 0, SourceKind.BUREAU, Trust.VERIFIED),
        fact(FactCode.BUREAU_MONTHLY_PAYMENTS, "20000", SourceKind.BUREAU, Trust.VERIFIED),
        fact(FactCode.HAS_TAX_DEBT, False),  # noqa: FBT003 — значение факта
    )


def test_snapshot_prefers_more_trusted_fact() -> None:
    # REQ-QLT-009: из двух значений одного параметра берётся более доверенное.
    declared = fact(FactCode.TAX_SYSTEM, "osno", trust=Trust.DECLARED)
    confirmed = fact(FactCode.TAX_SYSTEM, "usn_income", trust=Trust.CONFIRMED)
    assert snapshot_of(confirmed, declared).find_text(FactCode.TAX_SYSTEM) == "usn_income"


def test_snapshot_prefers_newer_fact_of_equal_trust() -> None:
    old = fact(FactCode.OPERATING_CITY, "Казань", obtained_at=NOW - timedelta(days=2))
    new = fact(FactCode.OPERATING_CITY, "Самара", obtained_at=NOW - timedelta(days=1))
    assert snapshot_of(old, new).find_text(FactCode.OPERATING_CITY) == "Самара"


def test_snapshot_drops_expired_fact_and_reports_it_stale() -> None:
    old = with_ttl(
        fact(
            FactCode.LEGAL_NAME,
            "ООО",
            SourceKind.REGISTRY,
            Trust.VERIFIED,
            obtained_at=NOW - timedelta(days=40),
        ),
        days=30,
    )
    snapshot = snapshot_of(old)
    assert snapshot.find(FactCode.LEGAL_NAME) is None
    assert snapshot.stale == (FactCode.LEGAL_NAME,)


def test_registry_fact_gets_expiry_from_parameter_definition() -> None:
    draft = FactDraft(
        code=FactCode.LEGAL_NAME,
        value="ООО",
        source=SourceKind.REGISTRY,
        trust=Trust.VERIFIED,
    )
    created = to_fact(draft, UUID(int=1), COMPANY, NOW)
    assert created.expires_at == NOW + timedelta(days=30)


@pytest.mark.parametrize(
    ("registry_name", "expected"),
    [
        ("Иванова Анна Сергеевна", True),
        ("ИВАНОВА  АННА  СЕРГЕЕВНА", True),
        ("Иванова Анна", True),
        ("Иванова Анна Петровна", False),
        ("Петрова Анна Сергеевна", False),
        ("Иванова", False),
    ],
)
def test_names_match_ignores_case_and_spaces(*, registry_name: str, expected: bool) -> None:
    assert names_match(USER_NAME, registry_name) is expected


def test_yo_and_ye_are_treated_equal() -> None:
    name = parse_person_name("Фёдорова", "Анна", "")
    assert names_match(name, "Федорова Анна Ивановна")


def test_healthy_company_gets_low_risk() -> None:
    # REQ-FUN-013
    score = find_risk(snapshot_of(*healthy()), TODAY)
    assert score is not None
    assert score.grade is RiskGrade.LOW


def test_no_revenue_means_no_score() -> None:
    assert find_risk(snapshot_of(), TODAY) is None


def test_delinquencies_lower_the_score() -> None:
    # REQ-FUN-013
    base = find_risk(snapshot_of(*healthy()), TODAY)
    with_delinquencies = (
        *healthy(),
        fact(
            FactCode.BUREAU_DELINQUENCIES_12M,
            2,
            SourceKind.BUREAU,
            Trust.VERIFIED,
            NOW + timedelta(seconds=1),
        ),
    )
    worse = find_risk(snapshot_of(*with_delinquencies), TODAY)
    assert base is not None
    assert worse is not None
    assert worse.points == base.points - 20


def test_young_company_with_low_revenue_is_high_risk() -> None:
    # REQ-FUN-013
    facts = (
        fact(FactCode.REVENUE_12M, "600000"),
        fact(FactCode.REGISTRATION_DATE, "2026-08-01", SourceKind.REGISTRY, Trust.VERIFIED),
    )
    score = find_risk(snapshot_of(*facts), TODAY)
    assert score is not None
    assert score.grade is RiskGrade.HIGH


def test_annuity_payment_matches_known_value() -> None:
    # 1 млн под 12% на 12 месяцев: 88 848,79 ₽ в месяц.
    payment = monthly_payment(Money(amount=Decimal(1_000_000)), TermMonths(value=12), Decimal(12))
    assert payment.amount == Decimal("88848.79")


def test_zero_rate_splits_amount_evenly() -> None:
    payment = monthly_payment(Money(amount=Decimal(120_000)), TermMonths(value=12), Decimal(0))
    assert payment.amount == Decimal("10000.00")


def _product(code: str) -> Product:
    return next(product for product in load_products() if product.code == code)


def test_offer_is_suitable_within_limits() -> None:
    # REQ-FUN-014: одна оценка, условия по продукту
    score = find_risk(snapshot_of(*healthy()), TODAY)
    assert score is not None
    need = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))
    verdict = evaluate_offer(_product("working-capital"), need, score, Decimal(2_000_000))
    assert isinstance(verdict, Suitable)
    assert verdict.annual_rate == annual_rate(_product("working-capital"), score)


def test_offer_reports_every_failed_condition() -> None:
    # REQ-FUN-004: причины понятны клиенту
    score = find_risk(snapshot_of(*healthy()), TODAY)
    assert score is not None
    need = NeedRequest(amount=Money(amount=Decimal(10_000)), term=TermMonths(value=60))
    verdict = evaluate_offer(_product("overdraft"), need, score, Decimal(2_000_000))
    assert isinstance(verdict, Unsuitable)
    assert len(verdict.reasons) == 2


def test_payment_above_revenue_share_is_refused() -> None:
    score = find_risk(snapshot_of(*healthy()), TODAY)
    assert score is not None
    need = NeedRequest(amount=Money(amount=Decimal(5_000_000)), term=TermMonths(value=6))
    verdict = evaluate_offer(_product("working-capital"), need, score, Decimal(100_000))
    assert isinstance(verdict, Unsuitable)
    assert any("40%" in reason for reason in verdict.reasons)


def test_money_is_formatted_with_non_breaking_spaces() -> None:
    assert format_money(Money(amount=Decimal(1_500_000))) == "1 500 000 ₽"


def test_percent_is_formatted_with_comma() -> None:
    assert format_percent(Decimal("16.50")) == "16,5%"


def _state(
    facts: tuple[Fact, ...],
    registry: SourceState = SourceState.DONE,
    consent: ConsentState = ConsentState.GIVEN,
    bureau: SourceState = SourceState.DONE,
) -> DossierState:
    return DossierState(
        snapshot=snapshot_of(*facts),
        user_name=USER_NAME,
        registry=registry,
        bureau=bureau,
        consent=consent,
    )


def _registry_facts(
    head: str = "Иванова Анна Сергеевна", status: str = "active"
) -> tuple[Fact, ...]:
    return (
        fact(FactCode.REGISTRY_STATUS, status, SourceKind.REGISTRY, Trust.VERIFIED),
        fact(FactCode.REGISTRY_HEAD_NAME, head, SourceKind.REGISTRY, Trust.VERIFIED),
    )


def _client_facts(role: str = "director") -> tuple[Fact, ...]:
    return (
        fact(FactCode.COMPANY_CONFIRMED, True, trust=Trust.CONFIRMED),  # noqa: FBT003
        fact(FactCode.CLIENT_ROLE, role),
        fact(FactCode.OPERATING_CITY, "Казань"),
        fact(FactCode.EMPLOYEES_COUNT, 12),
        fact(FactCode.TAX_SYSTEM, "usn_income"),
        fact(FactCode.DECLARED_MONTHLY_PAYMENTS, "20000"),
        fact(FactCode.DECLARED_DEBT_BALANCE, "400000"),
    )


def _kinds(state: DossierState) -> set[BlockerKind]:
    return {blocker.kind for blocker in assess_readiness(state).blockers}


def test_complete_dossier_can_submit() -> None:
    state = _state((*healthy(), *_registry_facts(), *_client_facts()))
    assert assess_readiness(state).can_submit


def test_registry_outage_blocks_submission_but_keeps_offers_when_revenue_known() -> None:
    # Решение мейнтейнера: при недоступном реестре предложения видны, заявку подать нельзя.
    state = _state(
        (fact(FactCode.REVENUE_12M, "24000000"),),
        registry=SourceState.RETRYING,
        consent=ConsentState.NOT_ASKED,
    )
    readiness = assess_readiness(state)
    assert BlockerKind.REGISTRY_UNAVAILABLE in _kinds(state)
    assert readiness.offers_available
    assert not readiness.can_submit


def test_liquidated_company_is_a_hard_stop() -> None:
    state = _state((*healthy(), *_registry_facts(status="liquidated"), *_client_facts()))
    readiness = assess_readiness(state)
    assert readiness.stop is not None
    assert readiness.stop.kind is BlockerKind.COMPANY_LIQUIDATED
    assert not readiness.offers_available


def test_unknown_inn_is_a_hard_stop() -> None:
    readiness = assess_readiness(_state((), registry=SourceState.NOT_FOUND))
    assert readiness.stop is not None
    assert readiness.stop.kind is BlockerKind.COMPANY_NOT_FOUND


def test_unconfirmed_company_blocks_submission() -> None:
    state = _state((*healthy(), *_registry_facts()))
    assert BlockerKind.COMPANY_NOT_CONFIRMED in _kinds(state)


def test_name_mismatch_blocks_a_director() -> None:
    state = _state((*healthy(), *_registry_facts(head="Петров Пётр Петрович"), *_client_facts()))
    assert BlockerKind.REPRESENTATIVE_MISMATCH in _kinds(state)


def test_name_mismatch_does_not_block_an_accountant() -> None:
    facts = (
        *healthy(),
        *_registry_facts(head="Петров Пётр Петрович"),
        *_client_facts("accountant"),
    )
    assert BlockerKind.REPRESENTATIVE_MISMATCH not in _kinds(_state(facts))


@pytest.mark.parametrize("consent", [ConsentState.NOT_ASKED, ConsentState.DECLINED])
def test_missing_bureau_consent_blocks_submission(consent: ConsentState) -> None:
    state = _state((*healthy(), *_registry_facts(), *_client_facts()), consent=consent)
    assert BlockerKind.CONSENT_MISSING in _kinds(state)


def test_pending_bureau_blocks_submission() -> None:
    facts = tuple(f for f in healthy() if f.source is not SourceKind.BUREAU)
    state = _state((*facts, *_registry_facts(), *_client_facts()), bureau=SourceState.LOADING)
    assert BlockerKind.BUREAU_UNAVAILABLE in _kinds(state)


def test_bureau_and_declared_payments_mismatch_creates_notice() -> None:
    facts = (
        *healthy(),
        *_registry_facts(),
        *_client_facts(),
        fact(FactCode.DECLARED_MONTHLY_PAYMENTS, "90000", obtained_at=NOW + timedelta(seconds=1)),
    )
    assert len(assess_readiness(_state(facts)).notices) == 1
