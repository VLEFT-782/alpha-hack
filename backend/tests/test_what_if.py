"""Что если и решение сразу: docs/features/what-if/spec.md (REQ-FUN-002, REQ-FUN-004,
REQ-FUN-015, REQ-FUN-021, REQ-QLT-007).

Ожидаемая сумма решения сразу считается в тесте перебором сумм с шагом 10 000 ₽ через `decide`:
так проверяется, что подсказка совпадает с настоящим решением, а не с формулой реализации.
"""

import re
from dataclasses import replace
from decimal import Decimal
from html import unescape
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from browser import Browser
from httpx import Response
from test_bank_web import submit
from test_guided_web import onboarded
from test_web import signed_in
from world import LLC_INN, World, good_bureau, no_history

from app.application.applications import ApplicationCreated, ApplicationExists
from app.application.company_steps import (
    confirm_company,
    give_bureau_consent,
    save_finance,
)
from app.application.dossier import Dossier, load_dossier
from app.application.forms import RawFinanceForm, parse_finance
from app.application.lifecycle import withdraw_application
from app.application.results import NoAccess, Refused
from app.application.review import (
    RawDecision,
    decide_application,
    parse_officer_decision,
    take_application,
)
from app.application.whatif import (
    Outlook,
    WhatIf,
    WhatIfView,
    current_what_if,
    instant_amounts,
    switch_to_instant,
    what_if,
)
from app.catalog.products import load_products
from app.domain.audit import AuditAction
from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus, NeedRequest, Product
from app.domain.dossier import User, UserRole
from app.domain.facts import HISTORY_PRESENT, FactCode
from app.domain.identity import parse_email
from app.domain.money import Money, TermMonths
from app.logic.decision import AutoOutcome, DecisionInput, decide, instant_amount, terms_for
from app.logic.formatting import format_money
from app.logic.scoring import (
    REASON_HEAVY_DEBT,
    REASON_TAX_DEBT,
    find_monthly_revenue,
    find_risk,
)
from app.ports.services import BureauFound, BureauNoHistory, BureauRecord

STEP = Decimal(10_000)
TERM = TermMonths(value=24)
RICH = Decimal(2_000_000)
INSTANT_LINE = "Решение сразу — до"
INSTANT_MARK = re.compile(r"Решение сразу(?! — до)")
SWITCH_BLOCK = "Можно получить решение сразу"
WHAT_IF = "Что если"
NOT_AN_APPLICATION = "Это расчёт по вашим данным, а не заявка"
NOT_UNDERSTOOD = "Не поняли значение"
SUBMITTED_TOAST = "Заявка подана. Мы сообщим о решении здесь."
WITHDRAW_SUMMARY = "Клиент отозвал заявку, чтобы получить решение сразу"
LINK = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.DOTALL)
HREF = re.compile(r'href="([^"]*)"')
APPLICATION_URL = re.compile(r"^/applications/([0-9a-f-]{36})")
OFFICER = "officer@example.ru"
STRANGER = "boris@example.ru"


# --- помощники ---------------------------------------------------------------


def catalog(code: str) -> Product:
    return next(p for p in load_products() if p.code == code)


def money(amount: int | Decimal) -> Money:
    return Money(amount=Decimal(amount))


def need(amount: int, term: int = 24) -> NeedRequest:
    return NeedRequest(amount=money(amount), term=TermMonths(value=term))


def approves(product: Product, term: TermMonths, data: DecisionInput, amount: Decimal) -> bool:
    terms = terms_for(product, data.risk_points, money(amount), term)
    return decide(replace(data, terms=terms)).outcome is AutoOutcome.APPROVE


def decision_data(
    product: Product,
    points: int,
    monthly: Decimal,
    *,
    has_history: bool = True,
    delinquencies: int = 0,
) -> DecisionInput:
    return DecisionInput(
        product=product,
        terms=terms_for(product, points, product.min_amount, TERM),
        risk_points=points,
        monthly_revenue=monthly,
        has_history=has_history,
        delinquencies=delinquencies,
    )


def reference_instant(product: Product, term: TermMonths, data: DecisionInput) -> Money | None:
    """Перебор всех сумм продукта с шагом 10 000 ₽: наибольшая, которую `decide` одобряет."""
    best: Money | None = None
    amount = product.min_amount.amount
    while amount <= product.max_amount.amount:
        if approves(product, term, data, amount):
            best = money(amount)
        amount += STEP
    return best


def expected_instant(world: World, dossier: Dossier, code: str, term: TermMonths) -> Money | None:
    """Сумма решения сразу по текущему досье, посчитанная перебором через `decide`."""
    snapshot = dossier.snapshot
    risk = find_risk(snapshot, world.clock.now().date())
    monthly = find_monthly_revenue(snapshot)
    assert risk is not None
    assert monthly is not None
    product = catalog(code)
    data = decision_data(
        product,
        risk.points,
        monthly,
        has_history=snapshot.find_text(FactCode.BUREAU_HISTORY) == HISTORY_PRESENT,
        delinquencies=snapshot.find_int(FactCode.BUREAU_DELINQUENCIES_12M) or 0,
    )
    return reference_instant(product, term, data)


def bureau(*, score: int = 780, payments: int = 20_000, delinquencies: int = 0) -> BureauFound:
    record = BureauRecord(
        score=score,
        delinquencies_12m=delinquencies,
        monthly_payments=money(payments),
        debt_balance=money(400_000),
    )
    return BureauFound(record=record, raw="{}")


@value_object
class Finance:
    """Финансы из анкеты клиента строками, как в форме."""

    revenue: str = "24000000"
    tax_debt: str = "no"
    payments: str = "20000"


def finance(world: World, user: User, company: UUID, data: Finance) -> None:
    raw = RawFinanceForm(
        revenue_12m=data.revenue,
        revenue_previous_12m="",
        has_tax_debt=data.tax_debt,
        has_loans="yes",
        monthly_payments=data.payments,
        debt_balance="400000",
    )
    save_finance(world.rt, user, company, parse_finance(raw))


def client(
    world: World,
    reply: BureauFound | BureauNoHistory | None = None,
    data: Finance | None = None,
    *,
    with_finance: bool = True,
) -> tuple[User, UUID]:
    """Клиент прошёл шаги досье; ответ бюро и финансы задаются тестом."""
    world.bureau.replies[LLC_INN.value] = reply or good_bureau()
    user = world.register()
    company = world.company_for(user)
    world.run_worker()
    confirm_company(world.rt, user, company)
    world.fill_details(user, company)
    give_bureau_consent(world.rt, user, company)
    world.run_worker()
    if with_finance:
        finance(world, user, company, data or Finance())
    return user, company


def dossier_of(world: World, user: User, company: UUID) -> Dossier:
    found = load_dossier(world.rt, user, company)
    assert isinstance(found, Dossier)
    return found


def waiting(world: World, amount: int = 4_000_000) -> tuple[User, UUID, Application]:
    """Заявка выше лимита автоматического одобрения продукта: ждёт специалиста."""
    user, company = client(world)
    application = world.submit(user, company, amount=amount)
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.MANUAL_REVIEW
    return user, company, application


def company_applications(world: World, company: UUID) -> list[Application]:
    return [a for a in world.tables.applications if a.company_id == company]


def text_of(html: str) -> str:
    """Видимый текст страницы: без тегов, неразрывные пробелы как обычные, пробелы схлопнуты."""
    plain = unescape(re.sub(r"<[^>]+>", " ", html))
    plain = plain.replace(" ", " ").replace(" ", " ")
    return re.sub(r"\s+", " ", plain)


def rubles(amount: Money) -> str:
    return format_money(amount).replace(" ", " ").replace(" ", " ")


def choose_links(html: str, amount: Money, term: int) -> list[str]:
    """Тексты ссылок, у которых в адресе сумма `amount` (целое без пробелов) и срок `term`."""
    wanted = {"amount": [str(int(amount.amount))], "term": [str(term)]}
    texts = []
    for attributes, inner in LINK.findall(html):
        href = HREF.search(attributes)
        if href is None:
            continue
        query = parse_qs(urlsplit(unescape(href.group(1))).query)
        if {key: query.get(key) for key in wanted} == wanted:
            texts.append(text_of(inner))
    return texts


def offers_list(browser: Browser, company: UUID, amount: int, term: int = 24) -> str:
    response = browser.client.get(f"/companies/{company}/offers/list?amount={amount}&term={term}")
    assert response.status_code == 200
    html: str = response.text
    return html


def what_if_fragment(browser: Browser, company: UUID, **params: str) -> str:
    query = {"amount": "1000000", "term": "24", "revenue": "24000000"}
    query |= {"payments": "20000", "tax_debt": "no"} | params
    response = browser.client.get(f"/companies/{company}/offers/what-if", params=query)
    assert response.status_code == 200, response.text
    return text_of(response.text)


def web_waiting(world: World) -> tuple[Browser, UUID, UUID]:
    browser, company = onboarded(world)
    application = submit(world, browser, company, amount="4000000")
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.MANUAL_REVIEW
    return browser, company, application


def post_instant(browser: Browser, application: UUID, request_key: str) -> Response:
    page = f"/applications/{application}"
    return browser.post(f"{page}/instant", page, request_key=request_key)


# --- сумма решения сразу: логика -------------------------------------------


def test_instant_amount_is_the_largest_approved_step_and_one_step_more_is_not() -> None:
    # REQ-FUN-015: X одобряется автоматически, X + 10 000 ₽ в пределах продукта — нет.
    product = catalog("working-capital")
    data = decision_data(product, 100, RICH)
    amount = instant_amount(product, TERM, 100, RICH, has_history=True, delinquencies=0)
    assert amount == money(3_000_000)
    assert approves(product, TERM, data, amount.amount)
    assert not approves(product, TERM, data, amount.amount + STEP)


def test_instant_amount_limited_by_payment_share_stops_at_the_boundary() -> None:
    # REQ-FUN-015: граница по доле платежа, а не по лимиту продукта.
    product = catalog("working-capital")
    monthly = Decimal(150_000)
    data = decision_data(product, 85, monthly)
    amount = instant_amount(product, TERM, 85, monthly, has_history=True, delinquencies=0)
    assert amount is not None
    assert amount.amount % STEP == 0
    assert product.min_amount.amount <= amount.amount < product.auto_approve_limit.amount
    assert approves(product, TERM, data, amount.amount)
    assert not approves(product, TERM, data, amount.amount + STEP)


@pytest.mark.parametrize(
    ("code", "term", "points", "monthly"),
    [
        ("working-capital", 24, 100, Decimal(2_000_000)),
        ("working-capital", 6, 75, Decimal(300_000)),
        ("investment", 36, 90, Decimal(900_000)),
        ("investment", 84, 70, Decimal(400_000)),
        ("overdraft", 12, 80, Decimal(250_000)),
        ("overdraft", 1, 100, Decimal(5_000_000)),
    ],
)
def test_instant_amount_matches_brute_force_over_decide(
    code: str, term: int, points: int, monthly: Decimal
) -> None:
    # REQ-FUN-015: подсказка совпадает с настоящим решением на любых данных.
    product = catalog(code)
    months = TermMonths(value=term)
    data = decision_data(product, points, monthly)
    found = instant_amount(product, months, points, monthly, has_history=True, delinquencies=0)
    assert found == reference_instant(product, months, data)


def test_instant_amount_never_exceeds_the_product_maximum() -> None:
    # REQ-FUN-015: граница по максимуму продукта, когда лимит автоматики равен максимуму.
    base = catalog("working-capital")
    product = replace(base, auto_approve_limit=base.max_amount)
    amount = instant_amount(product, TERM, 100, RICH, has_history=True, delinquencies=0)
    assert amount == base.max_amount


@pytest.mark.parametrize(
    "case",
    [(69, True, 0), (65, True, 0), (100, False, 0), (100, True, 3), (20, True, 0)],
    ids=["69-points", "65-points", "no-history", "delinquencies", "auto-reject"],
)
def test_no_instant_amount_when_rules_never_approve(case: tuple[int, bool, int]) -> None:
    # REQ-FUN-015: оценка ниже порога, нет истории или просрочки — суммы нет.
    points, has_history, delinquencies = case
    product = catalog("working-capital")
    amount = instant_amount(
        product, TERM, points, RICH, has_history=has_history, delinquencies=delinquencies
    )
    assert amount is None


def test_no_instant_amount_when_even_the_minimum_payment_is_too_large() -> None:
    # REQ-FUN-015: даже минимальная сумма продукта не проходит по доле платежа.
    product = catalog("investment")
    amount = instant_amount(
        product, TermMonths(value=12), 100, Decimal(50_000), has_history=True, delinquencies=0
    )
    assert amount is None


def test_instant_amount_at_seventy_points_exists_and_at_sixty_nine_does_not() -> None:
    # REQ-FUN-015: граница порога автоматического одобрения.
    product = catalog("working-capital")
    above = instant_amount(product, TERM, 70, RICH, has_history=True, delinquencies=0)
    below = instant_amount(product, TERM, 69, RICH, has_history=True, delinquencies=0)
    assert above is not None
    assert below is None


# --- суммы решения сразу по досье -------------------------------------------


def test_instant_amounts_for_dossier_cover_products_suitable_for_the_term() -> None:
    # REQ-FUN-015: для каждого продукта, подходящего при сроке, сумма как у `decide`.
    world = World()
    user, company = client(world)
    dossier = dossier_of(world, user, company)
    found = dict(instant_amounts(world.rt, dossier, TERM))
    assert set(found) == {"working-capital", "investment", "overdraft"}
    for code, amount in found.items():
        assert amount == expected_instant(world, dossier, code, TERM)
    short = dict(instant_amounts(world.rt, dossier, TermMonths(value=12)))
    assert set(short) == {"working-capital", "investment", "overdraft"}
    assert short["overdraft"] == expected_instant(world, dossier, "overdraft", TermMonths(value=12))


@pytest.mark.parametrize(
    "reply",
    [no_history(), bureau(score=500)],
    ids=["no-history", "low-score"],
)
def test_no_instant_amounts_without_history_or_with_low_score(
    reply: BureauFound | BureauNoHistory,
) -> None:
    # REQ-FUN-015: нет кредитной истории или оценка ниже порога — сумм нет.
    world = World()
    user, company = client(world, reply, Finance(revenue="5400000"))
    assert instant_amounts(world.rt, dossier_of(world, user, company), TERM) == ()


def test_no_instant_amounts_in_specification_mode() -> None:
    # REQ-FUN-021: в режиме спецификации автоматических решений нет.
    world = World(extended_process=False)
    user, company = client(world)
    assert instant_amounts(world.rt, dossier_of(world, user, company), TERM) == ()


# --- что если: расчёт ---------------------------------------------------------


def test_current_values_come_from_the_dossier_and_bureau_payments_win() -> None:
    # REQ-FUN-004: поля «что если» — текущие значения досье, платежи по данным бюро.
    world = World()
    user, company = client(world, bureau(payments=1_200_000), Finance(tax_debt="yes"))
    current = current_what_if(dossier_of(world, user, company))
    assert current == WhatIf(
        revenue_12m=money(24_000_000), monthly_payments=money(1_200_000), tax_debt=True
    )


def test_current_payments_are_declared_ones_without_bureau_data() -> None:
    # REQ-FUN-004: без данных бюро берутся заявленные платежи.
    world = World()
    user, company = client(world, no_history(), Finance(payments="35000"))
    current = current_what_if(dossier_of(world, user, company))
    assert current.monthly_payments == money(35_000)
    assert current.tax_debt is False


def test_unchanged_values_give_identical_outlooks_and_no_factor_changes() -> None:
    # REQ-FUN-004: граница — без изменений сравнение «сейчас» и «если» совпадает.
    world = World()
    user, company = client(world)
    dossier = dossier_of(world, user, company)
    view = what_if(world.rt, dossier, need(1_000_000), current_what_if(dossier))
    assert isinstance(view, WhatIfView)
    assert view.now == view.then
    assert (view.gone, view.added) == ((), ())
    assert view.now.suitable == 3
    assert view.now.instant == money(5_000_000)
    assert view.now.probability is not None


def test_lower_payments_remove_the_heavy_debt_factor_and_do_not_lower_probability() -> None:
    # REQ-FUN-004: уменьшили платежи — фактор долговой нагрузки уходит, вероятность не ниже.
    world = World()
    user, company = client(world, bureau(score=500, payments=1_200_000))
    dossier = dossier_of(world, user, company)
    change = replace(current_what_if(dossier), monthly_payments=money(20_000))
    view = what_if(world.rt, dossier, need(1_000_000), change)
    assert view is not None
    assert REASON_HEAVY_DEBT in view.gone
    assert REASON_HEAVY_DEBT not in view.added
    assert view.now.probability is not None
    assert view.then.probability is not None
    assert view.then.probability >= view.now.probability
    assert view.now.instant is None
    assert view.then.instant is not None


def test_slightly_lower_payments_keep_the_heavy_debt_factor() -> None:
    # REQ-FUN-004: граница — нагрузка всё ещё высокая, фактор не уходит.
    world = World()
    user, company = client(world, bureau(score=500, payments=1_200_000))
    dossier = dossier_of(world, user, company)
    change = replace(current_what_if(dossier), monthly_payments=money(1_100_000))
    view = what_if(world.rt, dossier, need(1_000_000), change)
    assert view is not None
    assert REASON_HEAVY_DEBT not in view.gone


def test_new_tax_debt_is_an_added_factor_and_does_not_raise_probability() -> None:
    # REQ-FUN-004: появившийся фактор помечен как добавившийся.
    world = World()
    user, company = client(world, bureau(score=500))
    dossier = dossier_of(world, user, company)
    change = replace(current_what_if(dossier), tax_debt=True)
    view = what_if(world.rt, dossier, need(1_000_000), change)
    assert view is not None
    assert REASON_TAX_DEBT in view.added
    assert REASON_TAX_DEBT not in view.gone
    assert view.now.probability is not None
    assert view.then.probability is not None
    assert view.then.probability <= view.now.probability


def test_higher_revenue_does_not_lower_the_largest_fitting_amount() -> None:
    # REQ-FUN-004: выросла выручка — наибольшая сумма по критериям подбора не меньше.
    world = World()
    user, company = client(world, data=Finance(revenue="6000000"))
    dossier = dossier_of(world, user, company)
    change = replace(current_what_if(dossier), revenue_12m=money(24_000_000))
    view = what_if(world.rt, dossier, need(1_000_000), change)
    assert view is not None
    assert view.now.largest_fitting is not None
    assert view.then.largest_fitting is not None
    assert view.then.largest_fitting.amount >= view.now.largest_fitting.amount
    assert view.then.suitable >= view.now.suitable


def test_lower_revenue_does_not_raise_the_largest_fitting_amount() -> None:
    # REQ-FUN-004: граница в обратную сторону — меньше выручка, сумма не больше.
    world = World()
    user, company = client(world)
    dossier = dossier_of(world, user, company)
    change = replace(current_what_if(dossier), revenue_12m=money(3_000_000))
    view = what_if(world.rt, dossier, need(1_000_000), change)
    assert view is not None
    assert view.now.largest_fitting is not None
    if view.then.largest_fitting is not None:
        assert view.then.largest_fitting.amount <= view.now.largest_fitting.amount


def test_what_if_has_no_probability_or_instant_in_specification_mode() -> None:
    # REQ-FUN-021: в режиме спецификации ни вероятности, ни суммы решения сразу.
    world = World(extended_process=False)
    user, company = client(world, bureau(score=500, payments=1_200_000))
    dossier = dossier_of(world, user, company)
    change = replace(current_what_if(dossier), monthly_payments=money(20_000))
    view = what_if(world.rt, dossier, need(1_000_000), change)
    assert view is not None
    assert (view.now.probability, view.then.probability) == (None, None)
    assert (view.now.instant, view.then.instant) == (None, None)
    assert REASON_HEAVY_DEBT in view.gone


def test_what_if_is_unavailable_without_revenue() -> None:
    # REQ-FUN-004: подбор недоступен — сравнения нет.
    world = World()
    user, company = client(world, with_finance=False)
    dossier = dossier_of(world, user, company)
    change = WhatIf(revenue_12m=money(24_000_000), monthly_payments=money(0), tax_debt=False)
    assert what_if(world.rt, dossier, need(1_000_000), change) is None


def test_what_if_changes_neither_facts_nor_applications_nor_audit() -> None:
    # REQ-QLT-007: расчёт ничего не сохраняет.
    world = World()
    user, company = client(world)
    dossier = dossier_of(world, user, company)
    before = (list(world.tables.facts), list(world.tables.applications), list(world.tables.audit))
    change = WhatIf(revenue_12m=money(1_000_000), monthly_payments=money(900_000), tax_debt=True)
    assert what_if(world.rt, dossier, need(1_000_000), change) is not None
    instant_amounts(world.rt, dossier, TERM)
    after = (list(world.tables.facts), list(world.tables.applications), list(world.tables.audit))
    assert after == before
    assert current_what_if(dossier_of(world, user, company)) == current_what_if(dossier)


def test_outlook_is_a_plain_value() -> None:
    # Интерфейс сравнения: «сейчас» и «если» — значения одного типа.
    world = World()
    user, company = client(world)
    dossier = dossier_of(world, user, company)
    view = what_if(world.rt, dossier, need(1_000_000), current_what_if(dossier))
    assert view is not None
    assert isinstance(view.now, Outlook)
    assert isinstance(view.then, Outlook)


# --- замена заявки: расчёт ---------------------------------------------------


def test_switch_withdraws_waiting_application_and_submits_instant_amount() -> None:
    # REQ-FUN-015, REQ-QLT-007: отзыв с записью аудита и новая заявка на X, тот же срок и продукт.
    world = World()
    user, company, old = waiting(world)
    instant = expected_instant(world, dossier_of(world, user, company), old.product_code, old.term)
    assert instant is not None
    result = switch_to_instant(world.rt, user, old.id, "switch-key-1")
    assert isinstance(result, ApplicationCreated), result
    fresh = result.application
    assert fresh.id != old.id
    assert (fresh.product_code, fresh.term, fresh.amount) == (old.product_code, old.term, instant)
    assert world.application(old.id).status is ApplicationStatus.WITHDRAWN
    withdrawn = [
        e
        for e in world.tables.audit
        if e.application_id == old.id and e.action is AuditAction.WITHDRAWN
    ]
    assert len(withdrawn) == 1
    summary = withdrawn[0].summary.replace(" ", " ")
    assert summary.startswith(WITHDRAW_SUMMARY)
    assert rubles(instant) in summary


def test_switched_application_is_approved_automatically_in_background() -> None:
    # REQ-FUN-015: сквозной — подача на сумму решения сразу одобряется фоновой обработкой.
    world = World()
    user, _company, old = waiting(world)
    result = switch_to_instant(world.rt, user, old.id, "switch-key-2")
    assert isinstance(result, ApplicationCreated), result
    world.decide_in_background()
    assert world.application(result.application.id).status is ApplicationStatus.APPROVED


def test_repeating_the_same_switch_creates_no_second_application() -> None:
    # REQ-QLT-007: повтор того же нажатия возвращает уже созданную заявку.
    world = World()
    user, company, old = waiting(world)
    first = switch_to_instant(world.rt, user, old.id, "switch-key-3")
    assert isinstance(first, ApplicationCreated), first
    count = len(company_applications(world, company))
    again = switch_to_instant(world.rt, user, old.id, "switch-key-3")
    assert isinstance(again, ApplicationExists), again
    assert again.application.id == first.application.id
    assert len(company_applications(world, company)) == count


def test_switch_of_application_that_no_longer_waits_changes_nothing() -> None:
    # REQ-QLT-007: заявка уже не ждёт специалиста — отказ с причиной, ничего не меняется.
    world = World()
    user, company, old = waiting(world)
    assert not isinstance(withdraw_application(world.rt, user, old.id), (Refused, NoAccess))
    before = list(world.tables.applications)
    result = switch_to_instant(world.rt, user, old.id, "switch-key-4")
    assert isinstance(result, Refused)
    assert result.reason
    assert world.tables.applications == before
    assert len(company_applications(world, company)) == 1


def test_switch_after_specialist_decision_changes_nothing() -> None:
    # REQ-QLT-007: специалист уже одобрил — заменить нельзя.
    world = World()
    user, company, old = waiting(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, old.id)
    raw = RawDecision(outcome="approve", note="Условия подходят", amount="", term="")
    decide_application(world.rt, officer, old.id, parse_officer_decision(raw))
    assert world.application(old.id).status is ApplicationStatus.APPROVED
    result = switch_to_instant(world.rt, user, old.id, "switch-key-5")
    assert isinstance(result, Refused)
    assert world.application(old.id).status is ApplicationStatus.APPROVED
    assert len(company_applications(world, company)) == 1


def test_switch_is_allowed_when_a_specialist_has_taken_the_application() -> None:
    # Решение в спецификации: взятую специалистом заявку клиент может заменить.
    world = World()
    user, _company, old = waiting(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, old.id)
    result = switch_to_instant(world.rt, user, old.id, "switch-key-6")
    assert isinstance(result, ApplicationCreated), result
    assert world.application(old.id).status is ApplicationStatus.WITHDRAWN


def test_switch_recounts_by_current_dossier_and_refuses_when_no_instant_amount() -> None:
    # REQ-FUN-015: сумма пересчитывается перед отзывом; суммы нет — ничего не меняется.
    world = World()
    user, company, old = waiting(world)
    finance(world, user, company, Finance(revenue="100000"))
    dossier = dossier_of(world, user, company)
    assert expected_instant(world, dossier, old.product_code, old.term) is None
    result = switch_to_instant(world.rt, user, old.id, "switch-key-7")
    assert isinstance(result, Refused)
    assert result.reason
    assert world.application(old.id).status is ApplicationStatus.MANUAL_REVIEW
    assert len(company_applications(world, company)) == 1


def test_switch_refuses_when_instant_amount_is_not_below_the_requested_one() -> None:
    # REQ-FUN-015: граница — сумма решения сразу выросла до суммы заявки, замена не нужна.
    world = World()
    user, company = client(world, data=Finance(revenue="1800000"))
    old = world.submit(user, company, amount=1_000_000)
    world.decide_in_background()
    assert world.application(old.id).status is ApplicationStatus.MANUAL_REVIEW
    finance(world, user, company, Finance())
    later = expected_instant(world, dossier_of(world, user, company), old.product_code, old.term)
    assert later is not None
    assert later.amount >= old.amount.amount
    result = switch_to_instant(world.rt, user, old.id, "switch-key-8")
    assert isinstance(result, Refused)
    assert world.application(old.id).status is ApplicationStatus.MANUAL_REVIEW
    assert len(company_applications(world, company)) == 1


def test_stranger_cannot_switch_an_application() -> None:
    # REQ-QLT-007: действие недоступно не владельцу.
    world = World()
    _user, company, old = waiting(world)
    stranger = world.register(STRANGER)
    result = switch_to_instant(world.rt, stranger, old.id, "switch-key-9")
    assert isinstance(result, NoAccess)
    assert world.application(old.id).status is ApplicationStatus.MANUAL_REVIEW
    assert len(company_applications(world, company)) == 1


# --- экран подбора -------------------------------------------------------------


def test_offers_show_instant_line_and_mark_when_amount_fits() -> None:
    # REQ-FUN-015: строка «Решение сразу — до X на N мес.» и отметка при сумме не больше X.
    world = World()
    browser, company = onboarded(world)
    html = offers_list(browser, company, 1_000_000)
    text = text_of(html)
    assert f"{INSTANT_LINE} 3 000 000 ₽ на 24 мес." in text
    assert f"{INSTANT_LINE} 5 000 000 ₽ на 24 мес." in text
    assert len(INSTANT_MARK.findall(text)) == 3
    assert choose_links(html, money(3_000_000), 24) == []
    assert choose_links(html, money(5_000_000), 24) == []


def test_offers_link_sets_instant_amount_when_amount_is_larger() -> None:
    # REQ-FUN-015: сумма больше X — ссылка «Выбрать X» с тем же сроком, без отметки.
    world = World()
    browser, company = onboarded(world)
    html = offers_list(browser, company, 6_000_000)
    links = choose_links(html, money(5_000_000), 24)
    assert any("Выбрать" in link for link in links)
    assert INSTANT_MARK.findall(text_of(html)) == []


def test_offers_mark_one_product_and_link_another_at_the_boundary() -> None:
    # REQ-FUN-015: граница — сумма между X двух продуктов.
    world = World()
    browser, company = onboarded(world)
    html = offers_list(browser, company, 3_010_000)
    links = choose_links(html, money(3_000_000), 24)
    assert any("Выбрать" in link for link in links)
    assert len(INSTANT_MARK.findall(text_of(html))) == 1


def test_full_offers_page_shows_instant_line_for_selected_term() -> None:
    # REQ-FUN-002, REQ-FUN-015: строка видна и на полном экране подбора.
    world = World()
    browser, company = onboarded(world)
    page = browser.client.get(f"/companies/{company}/offers?amount=1000000&term=12").text
    text = text_of(page)
    assert f"{INSTANT_LINE} 1 000 000 ₽ на 12 мес." in text


@pytest.mark.parametrize(
    "reply",
    [no_history(), bureau(score=500)],
    ids=["no-history", "low-score"],
)
def test_offers_have_no_instant_line_without_history_or_with_low_score(
    reply: BureauFound | BureauNoHistory,
) -> None:
    # REQ-FUN-015: оценка ниже порога или нет истории — строки нет.
    world = World()
    world.bureau.replies[LLC_INN.value] = reply
    browser, company = onboarded(world, revenue="5 400 000")
    text = text_of(offers_list(browser, company, 1_000_000))
    assert "Оборотный кредит" in text
    assert "Решение сразу" not in text


def test_specification_mode_has_no_instant_lines_and_no_probability() -> None:
    # REQ-FUN-021: в режиме спецификации нет ни строк «Решение сразу», ни вероятности.
    world = World(extended_process=False)
    browser, company = onboarded(world)
    page = text_of(browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text)
    assert "Решение сразу" not in page
    assert WHAT_IF in page
    assert "Решение сразу" not in text_of(offers_list(browser, company, 1_000_000))
    fragment = what_if_fragment(browser, company, payments="0", tax_debt="yes")
    assert "вероятност" not in fragment.lower()
    assert "Решение сразу" not in fragment


def test_submitting_instant_amount_from_the_line_is_approved_in_background() -> None:
    # REQ-FUN-015: сквозной — сумма из ссылки «Выбрать X» одобряется фоновой обработкой.
    world = World()
    browser, company = onboarded(world)
    html = offers_list(browser, company, 4_000_000)
    links = choose_links(html, money(3_000_000), 24)
    assert links
    application = submit(world, browser, company, amount="3000000")
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.APPROVED


# --- что если: экран -------------------------------------------------------------


def test_offers_page_has_what_if_block_with_a_note() -> None:
    # REQ-FUN-004: блок «Что если» и пояснение, что это не заявка.
    world = World()
    browser, company = onboarded(world)
    page = text_of(browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text)
    assert WHAT_IF in page
    assert NOT_AN_APPLICATION in page


def test_what_if_fragment_marks_heavy_debt_factor_and_shows_probability() -> None:
    # REQ-FUN-004: меньше платежей — в сравнении фактор долговой нагрузки и вероятность.
    world = World()
    world.bureau.replies[LLC_INN.value] = bureau(score=500, payments=1_200_000)
    browser, company = onboarded(world)
    fragment = what_if_fragment(browser, company, payments="20 000")
    assert REASON_HEAVY_DEBT in fragment
    assert "вероятност" in fragment.lower()
    assert NOT_UNDERSTOOD not in fragment


def test_what_if_fragment_names_added_tax_debt_factor() -> None:
    # REQ-FUN-004: появившийся фактор виден в сравнении.
    world = World()
    browser, company = onboarded(world)
    fragment = what_if_fragment(browser, company, tax_debt="yes")
    assert REASON_TAX_DEBT in fragment


@pytest.mark.parametrize(
    "params",
    [
        {"revenue": "много"},
        {"revenue": "-1000"},
        {"payments": "abc"},
        {"payments": "-5"},
    ],
    ids=["revenue-text", "revenue-negative", "payments-text", "payments-negative"],
)
def test_bad_value_in_what_if_is_replaced_by_current_and_reported(params: dict[str, str]) -> None:
    # REQ-FUN-004: не число или отрицательное — берётся текущее и показано «Не поняли значение».
    world = World()
    browser, company = onboarded(world)
    fragment = what_if_fragment(browser, company, **params)
    assert NOT_UNDERSTOOD in fragment


def test_good_values_with_spaces_are_understood() -> None:
    # REQ-FUN-004: граница — числа с пробелами корректны.
    world = World()
    browser, company = onboarded(world)
    fragment = what_if_fragment(browser, company, revenue="30 000 000", payments="0")
    assert NOT_UNDERSTOOD not in fragment


def test_using_what_if_changes_neither_dossier_nor_applications() -> None:
    # REQ-QLT-007: пользование «Что если» ничего не сохраняет.
    world = World()
    browser, company = onboarded(world)
    before = (list(world.tables.facts), list(world.tables.applications), list(world.tables.audit))
    for params in ({"revenue": "1000000"}, {"payments": "900000", "tax_debt": "yes"}):
        what_if_fragment(browser, company, **params)
    after = (list(world.tables.facts), list(world.tables.applications), list(world.tables.audit))
    assert after == before


# --- страница заявки: решение сразу вместо ожидания --------------------------------


def test_waiting_application_page_offers_instant_amount() -> None:
    # REQ-FUN-015: блок «Можно получить решение сразу» и кнопка «Подать на X».
    world = World()
    browser, _company, application = web_waiting(world)
    html = browser.client.get(f"/applications/{application}").text
    text = text_of(html)
    assert SWITCH_BLOCK in text
    assert "Подать на 3 000 000 ₽" in text
    assert f'action="/applications/{application}/instant"' in html


def test_application_page_has_no_switch_block_without_instant_amount() -> None:
    # REQ-FUN-015: ждёт специалиста из-за отсутствия истории — суммы нет, блока нет.
    world = World()
    world.bureau.replies[LLC_INN.value] = no_history()
    browser, company = onboarded(world)
    application = submit(world, browser, company, amount="4000000")
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.MANUAL_REVIEW
    assert SWITCH_BLOCK not in text_of(browser.client.get(f"/applications/{application}").text)


def test_application_page_has_no_switch_block_when_instant_is_not_below_amount() -> None:
    # REQ-FUN-015: граница — сумма решения сразу не меньше суммы заявки.
    world = World()
    browser, company = onboarded(world, revenue="1 800 000")
    application = submit(world, browser, company)
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.MANUAL_REVIEW
    page = f"/applications/{application}"
    assert SWITCH_BLOCK in text_of(browser.client.get(page).text)
    company_page = f"/companies/{company}"
    browser.post(
        f"{company_page}/finance",
        company_page,
        revenue_12m="24 000 000",
        revenue_previous_12m="",
        has_tax_debt="no",
        has_loans="yes",
        monthly_payments="20000",
        debt_balance="400000",
    )
    assert SWITCH_BLOCK not in text_of(browser.client.get(page).text)


def test_approved_application_page_has_no_switch_block() -> None:
    # REQ-FUN-015: заявка не ждёт специалиста — блока нет.
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    world.decide_in_background()
    assert world.application(application).status is ApplicationStatus.APPROVED
    assert SWITCH_BLOCK not in text_of(browser.client.get(f"/applications/{application}").text)


def test_confirmed_switch_opens_the_new_application_with_a_toast() -> None:
    # REQ-FUN-015, REQ-QLT-007: прежняя отозвана, новая на X, клиент на её странице.
    world = World()
    browser, company, application = web_waiting(world)
    response = post_instant(browser, application, world.ids.new_token())
    assert response.status_code == 303, response.text
    found = APPLICATION_URL.search(browser.location(response))
    assert found is not None
    fresh = world.application(UUID(found.group(1)))
    assert fresh.id != application
    assert (fresh.product_code, fresh.term.value, fresh.amount) == (
        "working-capital",
        24,
        money(3_000_000),
    )
    assert world.application(application).status is ApplicationStatus.WITHDRAWN
    assert any(
        e.application_id == application
        and e.action is AuditAction.WITHDRAWN
        and e.summary.startswith(WITHDRAW_SUMMARY)
        for e in world.tables.audit
    )
    assert len(company_applications(world, company)) == 2
    page = browser.client.get(browser.location(response)).text
    assert SUBMITTED_TOAST in text_of(page)
    world.decide_in_background()
    assert world.application(fresh.id).status is ApplicationStatus.APPROVED


def test_repeated_switch_click_creates_no_second_application() -> None:
    # REQ-QLT-007: повтор того же нажатия не создаёт вторую заявку.
    world = World()
    browser, company, application = web_waiting(world)
    key = world.ids.new_token()
    first = post_instant(browser, application, key)
    assert first.status_code == 303, first.text
    again = browser.client.post(
        f"/applications/{application}/instant",
        data={"csrf": browser.csrf("/companies/new"), "request_key": key},
    )
    assert again.status_code < 500
    assert len(company_applications(world, company)) == 2


def test_switch_of_no_longer_waiting_application_shows_reason_and_changes_nothing() -> None:
    # REQ-QLT-007: специалист уже решил — страница заявки с причиной (409), без изменений.
    world = World()
    browser, company, application = web_waiting(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, application)
    raw = RawDecision(outcome="approve", note="Условия подходят", amount="", term="")
    decide_application(world.rt, officer, application, parse_officer_decision(raw))
    before = list(world.tables.applications)
    response = post_instant(browser, application, world.ids.new_token())
    assert response.status_code == 409
    assert world.tables.applications == before
    with world.storage.transaction() as repos:
        owner = repos.users.find_by_email(parse_email("anna@example.ru"))
    assert owner is not None
    refused = switch_to_instant(world.rt, owner, application, world.ids.new_token())
    assert isinstance(refused, Refused)
    assert text_of(refused.reason) in text_of(response.text)
    assert len(company_applications(world, company)) == 1


def test_stranger_sees_no_switch_block_and_cannot_switch() -> None:
    # REQ-QLT-007: не владелец — блока нет, действие даёт 404.
    world = World()
    _owner, company, application = web_waiting(world)
    stranger = signed_in(world, STRANGER)
    page = stranger.client.get(f"/applications/{application}")
    assert SWITCH_BLOCK not in text_of(page.text)
    response = stranger.client.post(
        f"/applications/{application}/instant",
        data={"csrf": stranger.csrf("/companies/new"), "request_key": world.ids.new_token()},
    )
    assert response.status_code == 404
    assert world.application(application).status is ApplicationStatus.MANUAL_REVIEW
    assert len(company_applications(world, company)) == 1
