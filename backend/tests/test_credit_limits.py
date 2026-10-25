"""Рыночные условия продуктов и кредитный лимит компании (docs/features/credit-limits/spec.md,
REQ-FUN-014, 015, 023, REQ-QLT-019)."""

from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest
from test_web import finished_path
from world import World

from app.application.applications import SubmissionRefused, SubmissionRequest, submit_application
from app.application.runtime import Runtime
from app.catalog.products import load_products, parse_catalog
from app.domain.base import InvariantError
from app.domain.credit import (
    ApplicationStatus,
    NeedRequest,
    Product,
    RiskScore,
    Suitable,
    Unsuitable,
)
from app.domain.money import Money, TermMonths
from app.logic.capacity import CapacityUse, credit_capacity, used_weight
from app.logic.offers import evaluate_offer

NEED = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))
REVENUE = Decimal(2_000_000)


@pytest.mark.parametrize(
    ("points", "capacity"),
    [
        (100, 10),
        (85, 10),
        (84, 6),
        (70, 6),
        (69, 4),
        (55, 4),
        (54, 2),
        (40, 2),
        (39, 1),
        (30, 1),
        (29, 0),
        (0, 0),
    ],
)
def test_capacity_depends_on_risk_score(points: int, capacity: int) -> None:
    assert credit_capacity(points) == capacity


def product(code: str) -> Product:
    return next(p for p in load_products() if p.code == code)


def test_catalog_has_market_terms_and_weights() -> None:
    working, overdraft, investment = (
        product("working-capital"),
        product("overdraft"),
        product("investment"),
    )
    assert working.min_amount.amount == 100_000
    assert working.max_amount.amount == 5_000_000
    assert (working.min_term.value, working.max_term.value) == (1, 36)
    assert working.base_rate == 18
    assert overdraft.max_amount.amount == 10_000_000
    assert (overdraft.min_term.value, overdraft.max_term.value) == (1, 30)
    assert overdraft.base_rate == 10
    assert investment.min_amount.amount == 300_000
    assert investment.max_amount.amount == 30_000_000
    assert (investment.min_term.value, investment.max_term.value) == (12, 60)
    assert investment.base_rate == 14
    assert (overdraft.weight, working.weight, investment.weight) == (1, 2, 4)


def test_catalog_without_weight_is_rejected() -> None:
    text = """
[[products]]
code = "x"
title = "X"
description = "d"
min_amount = "1000"
max_amount = "2000"
min_term_months = 1
max_term_months = 2
base_rate = "10"
min_score = 1
auto_approve_limit = "1000"
"""
    with pytest.raises(InvariantError):
        parse_catalog(text)


def reasons_for(item: Product, remaining_capacity: CapacityUse | None) -> tuple[str, ...]:
    verdict = evaluate_offer(
        item, NEED, RiskScore(points=100, reasons=()), REVENUE, remaining_capacity
    )
    return verdict.reasons if isinstance(verdict, Unsuitable) else ()


def test_product_heavier_than_free_limit_is_unsuitable() -> None:
    reasons = reasons_for(product("investment"), CapacityUse(capacity=10, used=7))
    assert any("Кредитный лимит компании исчерпан" in reason for reason in reasons)
    assert any("свободно 3 из 10" in reason and "нужно 4" in reason for reason in reasons)


def test_product_that_fits_the_limit_is_not_blocked() -> None:
    verdict = evaluate_offer(
        product("investment"),
        NEED,
        RiskScore(points=100, reasons=()),
        REVENUE,
        CapacityUse(capacity=10, used=6),
    )
    assert isinstance(verdict, Suitable)


def test_zero_capacity_says_new_credits_are_unavailable() -> None:
    reasons = reasons_for(product("overdraft"), CapacityUse(capacity=0, used=0))
    assert any("новые кредиты недоступны" in reason for reason in reasons)


def test_no_capacity_info_changes_nothing() -> None:
    assert isinstance(
        evaluate_offer(product("overdraft"), NEED, RiskScore(points=100, reasons=()), REVENUE),
        Suitable,
    )


def test_other_reasons_stay_with_the_limit_reason() -> None:
    low = RiskScore(points=10, reasons=())
    verdict = evaluate_offer(
        product("investment"), NEED, low, REVENUE, CapacityUse(capacity=0, used=0)
    )
    assert isinstance(verdict, Unsuitable)
    assert any("Оценка риска ниже" in reason for reason in verdict.reasons)
    assert any("лимит" in reason.lower() or "недоступны" in reason for reason in verdict.reasons)


def test_only_live_applications_occupy_the_limit() -> None:
    products = load_products()
    items = [
        ("working-capital", ApplicationStatus.IN_PROCESSING),
        ("overdraft", ApplicationStatus.MANUAL_REVIEW),
        ("investment", ApplicationStatus.COUNTER_OFFER),
        ("working-capital", ApplicationStatus.APPROVED),
        ("overdraft", ApplicationStatus.SIGNED),
        ("investment", ApplicationStatus.DISBURSED),
        ("investment", ApplicationStatus.REJECTED),
        ("working-capital", ApplicationStatus.WITHDRAWN),
    ]
    assert used_weight(items, products) == 2 + 1 + 4 + 2 + 1 + 4
    assert used_weight([], products) == 0
    assert used_weight([("investment", ApplicationStatus.REJECTED)], products) == 0


def heavy_runtime(world: World) -> Runtime:
    heavy = tuple(replace(p, weight=6) for p in world.rt.products)
    return replace(world.rt, own_products=heavy)


def request(world: World, company: UUID, product_code: str) -> SubmissionRequest:
    return SubmissionRequest(
        company_id=company,
        product_code=product_code,
        need=NEED,
        request_key=world.ids.new_token(),
    )


def test_submission_is_refused_when_the_limit_is_used_up() -> None:
    world = World()
    user = world.register()
    company = world.onboard(user)
    rt = heavy_runtime(world)

    first = submit_application(rt, user, request(world, company, "working-capital"))
    assert not isinstance(first, SubmissionRefused)
    second = submit_application(rt, user, request(world, company, "overdraft"))

    assert isinstance(second, SubmissionRefused)
    assert any("Кредитный лимит компании исчерпан" in reason for reason in second.reasons)


def test_independent_light_products_still_fit_a_strong_company() -> None:
    world = World()
    user = world.register()
    company = world.onboard(user)
    for code in ("overdraft", "working-capital", "investment"):
        result = submit_application(world.rt, user, request(world, company, code))
        assert not isinstance(result, SubmissionRefused), (code, result)


def test_offers_page_shows_the_limit() -> None:
    world = World()
    browser, company = finished_path(world)
    html = browser.client.get(f"/companies/{company}/offers").text
    assert "Кредитный лимит" in html
    assert "занято 0 из 10" in html
    assert "вес 4" in html
