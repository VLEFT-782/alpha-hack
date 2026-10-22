"""Проводник глазами клиента: план действий, смысл условий, живой статус (guided-experience)."""

import re
from decimal import Decimal
from uuid import UUID

from browser import Browser
from test_bank_web import manual_case, submit
from test_web import open_company, signed_in
from world import LLC_INN, World, bad_bureau

from app.domain.credit import ApplicationStatus
from app.domain.money import Money
from app.ports.services import BureauFound, BureauRecord

MEANING = "Что это значит для вашего бизнеса"
PLAN = "Что можно сделать"
OFFER_LINK = re.compile(r'href="/companies/[0-9a-f-]{36}/offers\?amount=(\d+)&amp;term=(\d+)"')


def onboarded(
    world: World, revenue: str = "24 000 000", loans: str = "20000"
) -> tuple[Browser, UUID]:
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    world.run_worker()
    browser.post(f"{page}/confirm", page)
    browser.post(
        f"{page}/details", page, role="director", city="Казань", employees="12", tax_system="osno"
    )
    browser.post(f"{page}/consent", page, decision="give")
    world.run_worker()
    browser.post(
        f"{page}/finance",
        page,
        revenue_12m=revenue,
        revenue_previous_12m="",
        has_tax_debt="no",
        has_loans="yes",
        monthly_payments=loans,
        debt_balance="400000",
    )
    return browser, company


def test_offers_show_what_conditions_mean_for_the_business() -> None:
    browser, company = onboarded(World())
    html = browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text
    assert MEANING in html
    assert "среднемесячной выручки" in html
    assert "На срок 36 мес." in html
    assert "Ориентир по вашим данным, не обещание" in html


def test_no_revenue_means_no_meaning_block() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    html = browser.client.get(f"/companies/{company}/offers").text
    assert MEANING not in html


def test_unsuitable_product_gets_a_step_with_the_largest_fitting_amount() -> None:
    browser, company = onboarded(World(), revenue="6 000 000")
    html = browser.client.get(f"/companies/{company}/offers?amount=5000000&term=24").text
    assert PLAN in html
    assert "Снизьте сумму до" in html
    found = OFFER_LINK.search(html)
    assert found is not None
    assert int(found.group(1)) < 5_000_000
    assert found.group(2) == "24"


def test_waiting_application_has_no_plan_and_no_hidden_thresholds() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    page = browser.client.get(f"/applications/{application}").text
    assert PLAN not in page
    assert "Ожидайте решения" in page
    assert 'href="/support"' in page


def test_application_with_specialist_has_no_plan_and_no_hidden_thresholds() -> None:
    world = World()
    browser, application = manual_case(world)
    assert world.application(application).status is ApplicationStatus.MANUAL_REVIEW
    page = browser.client.get(f"/applications/{application}").text.replace(" ", " ")
    assert PLAN not in page
    assert "Ожидайте решения" in page
    assert 'href="/support"' in page
    assert "30%" not in page
    assert "лимит" not in page.lower()
    assert "3 000 000" not in page


def rejected_by_risk(world: World) -> tuple[Browser, UUID]:
    record = BureauRecord(
        score=380,
        delinquencies_12m=2,
        monthly_payments=Money(amount=Decimal(0)),
        debt_balance=Money(amount=Decimal(0)),
    )
    world.bureau.replies[LLC_INN.value] = BureauFound(record=record, raw="{}")
    browser, company = onboarded(world, revenue="5 400 000", loans="0")
    return browser, submit_overdraft(world, browser, company)


def submit_overdraft(world: World, browser: Browser, company: UUID) -> UUID:
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": "overdraft",
            "amount": "500000",
            "term": "12",
            "request_key": world.ids.new_token(),
        },
    )
    assert response.status_code == 303, response.text
    return UUID(browser.location(response).rsplit("/", 1)[1])


def test_rejection_by_risk_offers_amount_step_and_factor_advice() -> None:
    world = World()
    browser, application = rejected_by_risk(world)
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.REJECTED
    page = browser.client.get(f"/applications/{application}").text
    assert PLAN in page
    assert "Ориентир по критериям подбора" in page
    assert OFFER_LINK.search(page) is not None
    assert "Платите без просрочек" in page
    assert 'href="/support"' in page


def test_rejection_by_delinquencies_advises_to_wait_without_amount_step() -> None:
    world = World()
    world.bureau.replies[LLC_INN.value] = bad_bureau()
    browser, company = onboarded(world, revenue="24 000 000", loans="0")
    application = submit_overdraft(world, browser, company)
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.REJECTED
    page = browser.client.get(f"/applications/{application}").text
    assert PLAN in page
    assert "Подайте заявку позже" in page
    assert "Ориентир по критериям подбора" not in page
    assert 'href="/support"' in page
