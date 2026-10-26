"""Совместимость нового оформления с выпиской и расчётом «что если»."""

import re
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

import pytest
from test_bank_statement import field_value, full_raw
from test_decision import data
from test_guided_web import onboarded
from test_what_if import choose_links, money, text_of
from world import LLC_INN, World, no_history

from app.catalog.products import load_products
from app.domain.base import InvariantError
from app.domain.policy import BUILTIN_POLICY, PolicyParams
from app.logic.decision import AutoOutcome, decide, explain
from app.logic.offers import OfferFilter

BOOSTED = {"HX-Request": "true", "HX-Boosted": "true"}


@pytest.mark.parametrize("has_history", [True, False])
def test_filtered_product_keeps_instant_decision_based_on_dossier(*, has_history: bool) -> None:
    # REQ-FUN-002, REQ-FUN-015: фильтр не меняет право на мгновенное решение.
    world = World()
    if not has_history:
        world.bureau.replies[LLC_INN.value] = no_history()
    browser, company = onboarded(world)

    response = browser.client.get(
        f"/companies/{company}/offers/list",
        params={"amount": "4000000", "term": "24", "product": "working-capital"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    assert response.text.count('class="card offer-card"') == 1
    if has_history:
        assert "Решение сразу" in text_of(response.text)
        assert choose_links(response.text, money(3_000_000), 24)
    else:
        assert "Решение сразу" not in text_of(response.text)


def test_what_if_stays_available_when_offer_filter_hides_every_product() -> None:
    # REQ-FUN-004, REQ-QLT-007: фильтр не убирает расчёт и не превращает его в заявку.
    world = World()
    browser, company = onboarded(world)
    before = (list(world.tables.facts), list(world.tables.applications))
    params = {"amount": "1000000", "term": "24", "max_payment": "1"}

    page = browser.client.get(f"/companies/{company}/offers", params=params, headers=BOOSTED)
    fragment = browser.client.get(
        f"/companies/{company}/offers/what-if",
        params={**params, "revenue": "много", "payments": "20000", "tax_debt": "no"},
        headers={"HX-Request": "true"},
    )

    assert page.status_code == 200
    assert "data-filtered-empty" in page.text
    assert "Что если" in text_of(page.text)
    assert fragment.status_code == 200
    assert "Не поняли значение" in text_of(fragment.text)
    assert (world.tables.facts, world.tables.applications) == before


def test_statement_example_download_bypasses_boosted_page_navigation() -> None:
    # REQ-CON-002, REQ-FUN-010: пример остаётся файлом при общей навигации без reload.
    browser, company = onboarded(World())
    sample_path = f"/companies/{company}/statement/sample"

    page = browser.client.get(f"/companies/{company}", headers=BOOSTED)
    sample = browser.client.get(sample_path)

    link = re.search(r'<a\b[^>]*href="' + re.escape(sample_path) + r'"[^>]*>', page.text)
    assert link is not None
    assert 'hx-boost="false"' in link.group()
    assert sample.status_code == 200
    assert "attachment" in sample.headers["content-disposition"]
    assert sample.content.startswith(b"1CClientBankExchange")


@pytest.mark.parametrize("valid", [True, False])
def test_boosted_statement_upload_preserves_finance_confirmation(*, valid: bool) -> None:
    # REQ-FUN-010, REQ-FUN-007: boosted-форма заполняет анкету, но не сохраняет её.
    world = World()
    browser, company = onboarded(world)
    page = f"/companies/{company}"
    before = list(world.tables.facts)

    response = browser.client.post(
        f"{page}/statement",
        data={"csrf": browser.csrf(page)},
        files={"file": ("statement.txt", full_raw() if valid else b"invalid", "text/plain")},
        headers=BOOSTED,
    )

    assert response.status_code == (200 if valid else 400)
    assert world.tables.facts == before
    if valid:
        assert field_value(response.text, "revenue_12m") == "12000000"
        assert field_value(response.text, "monthly_payments") == "30000"
        assert "По выписке" in response.text
    else:
        assert "Это не выписка в формате 1С" in text_of(response.text)


@pytest.mark.parametrize("cap", [None, Decimal("0.01"), Decimal("100000")])
def test_offer_filter_accepts_finite_positive_cap_or_no_cap(cap: Decimal | None) -> None:
    # REQ-FUN-002: допустимая граница лимита платежа не меняется в фильтре.
    offer_filter = OfferFilter(max_payment=cap)

    assert offer_filter.max_payment == cap


@pytest.mark.parametrize("cap", ["NaN", "Infinity", "-Infinity", "0", "-0.01"])
def test_offer_filter_rejects_invalid_payment_cap(cap: str) -> None:
    # REQ-FUN-002: нечисловой, бесконечный или неположительный лимит недопустим.
    with pytest.raises(InvariantError):
        OfferFilter(max_payment=Decimal(cap))


def test_offer_filter_is_immutable() -> None:
    # REQ-FUN-002: созданный фильтр нельзя превратить в невалидный.
    offer_filter = OfferFilter(max_payment=Decimal("0.01"))

    with pytest.raises(FrozenInstanceError):
        # Проверяем отказ при присваивании во время работы, несмотря на запрет проверки типов.
        offer_filter.max_payment = Decimal(0)  # type: ignore[misc]


@pytest.mark.parametrize(
    ("policy", "delinquencies", "outcome", "rule_index", "threshold"),
    [
        (replace(BUILTIN_POLICY, auto_approve_from=95), 0, AutoOutcome.MANUAL, 2, "не ниже 95"),
        (
            replace(BUILTIN_POLICY, auto_approve_from=100, auto_reject_below=95),
            0,
            AutoOutcome.REJECT,
            1,
            "не ниже 95",
        ),
        (replace(BUILTIN_POLICY, reject_delinquencies=1), 1, AutoOutcome.REJECT, 0, "меньше 1"),
        (
            replace(BUILTIN_POLICY, auto_payment_share=Decimal("0.1")),
            0,
            AutoOutcome.MANUAL,
            4,
            "не больше 10,0%",
        ),
    ],
    ids=["approval-score", "rejection-score", "delinquencies", "payment-share"],
)
def test_decision_and_explanation_use_supplied_policy(
    policy: PolicyParams,
    delinquencies: int,
    outcome: AutoOutcome,
    rule_index: int,
    threshold: str,
) -> None:
    # REQ-FUN-014, REQ-FUN-022: решение и объяснение используют одну переданную политику.
    product = next(item for item in load_products() if item.code == "working-capital")
    current = data(product, delinquencies=delinquencies)
    current = replace(
        current, monthly_revenue=current.terms.monthly_payment.amount / Decimal("0.2")
    )
    changed = replace(current, policy=policy)

    decision = decide(changed)
    rules = explain(changed)

    assert decide(current).outcome is AutoOutcome.APPROVE
    assert decision.outcome is outcome
    assert rules[rule_index].threshold == threshold
    assert not rules[rule_index].passed
    if outcome is AutoOutcome.MANUAL:
        assert decision.bank_reasons
