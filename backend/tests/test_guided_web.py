"""Проводник глазами клиента: план действий, смысл условий, живой статус (guided-experience)."""

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from browser import Browser
from test_bank_web import manual_case, staff_browser, submit
from test_web import open_company, signed_in
from world import LLC_INN, World, bad_bureau, llc_record, no_history

from app.application.audit import SYSTEM, AuditDraft, write_audit
from app.application.lifecycle import Moved
from app.application.review import (
    RawDecision,
    decide_application,
    parse_officer_decision,
    release_application,
    take_application,
)
from app.domain.audit import AuditAction
from app.domain.credit import ApplicationStatus
from app.domain.dossier import UserRole
from app.domain.identity import parse_inn, with_checksum
from app.domain.money import Money
from app.domain.system import OpsConfig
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


def test_suitable_offer_opens_overpayment_and_charts() -> None:
    browser, company = onboarded(World())
    html = browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text
    assert "Переплата и график платежей" in html
    assert "Переплата" in html
    assert html.count('class="repayment-chart"') >= 3
    assert "Из чего складывается выплата" in html
    assert "Платёж по месяцам" in html
    assert "Остаток долга" in html


def test_unsuitable_offer_has_no_charts() -> None:
    browser, company = onboarded(World(), revenue="6 000 000")
    html = browser.client.get(f"/companies/{company}/offers?amount=5000000&term=24").text
    assert "Не подходит" in html
    suitable_cards = html.count("Подходит")
    assert html.count("Переплата и график платежей") == suitable_cards


def submit_product(
    world: World, browser: Browser, company: UUID, product: str, term: str = "12"
) -> int:
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": product,
            "amount": "300000",
            "term": term,
            "request_key": world.ids.new_token(),
        },
    )
    return int(response.status_code)


def test_company_submits_independent_applications_for_different_products() -> None:
    world = World()
    browser, company = onboarded(world)
    first = submit(world, browser, company, amount="300000")
    assert submit_product(world, browser, company, "overdraft") == 303
    listing = browser.client.get("/applications").text
    assert str(first) in listing
    assert listing.count("/applications/") >= 2


def test_same_product_cannot_be_applied_for_twice() -> None:
    world = World()
    browser, company = onboarded(world)
    submit(world, browser, company, amount="300000")
    assert submit_product(world, browser, company, "working-capital", "24") != 303


def test_offers_page_marks_the_product_that_already_has_an_application() -> None:
    world = World()
    browser, company = onboarded(world)
    before = browser.client.get(f"/companies/{company}/offers?amount=300000&term=12").text
    assert "подана отдельно" not in before
    assert "уже есть заявка в работе" not in before
    submit(world, browser, company, amount="300000")
    after = browser.client.get(f"/companies/{company}/offers?amount=300000&term=12").text
    assert "подана отдельно" in after
    assert "По этому продукту уже есть заявка в работе" in after
    assert "Выбрать и подать заявку" in after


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
    assert "отказ связан с оценкой риска" in page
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
    assert "По критериям подбора" not in page
    assert "Снизьте сумму" not in page
    assert 'href="/support"' in page


OFFICER = "officer@example.ru"


def two_waiting(world: World) -> tuple[UUID, UUID]:
    """Две заявки без кредитной истории подряд: обе у специалиста, первая подана раньше."""
    first_inn, second_inn = (
        parse_inn(with_checksum("770812346")),
        parse_inn(with_checksum("770812347")),
    )
    ids = []
    for index, inn in enumerate((first_inn, second_inn)):
        world.registry.replies[inn.value] = llc_record()
        world.bureau.replies[inn.value] = no_history()
        user = world.register(f"client{index}@example.ru")
        ids.append(world.submit(user, world.onboard(user, inn)).id)
        world.clock.advance(timedelta(seconds=1))
    world.decide_in_background()
    return ids[0], ids[1]


def client_page(world: World, application: UUID, email: str) -> str:
    browser = Browser(world)
    assert browser.login(email).status_code == 303
    page: str = browser.client.get(f"/applications/{application}").text
    return page


def test_waiting_client_sees_how_many_are_ahead_and_when_taken_the_specialist() -> None:
    world = World()
    first, second = two_waiting(world)
    assert "Перед вашей заявкой в очереди никого нет" in client_page(
        world, first, "client0@example.ru"
    )
    assert "Перед вашей заявкой в очереди: 1" in client_page(world, second, "client1@example.ru")
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, first)
    taken = client_page(world, first, "client0@example.ru")
    assert "Заявку рассматривает специалист банка" in taken
    assert "Перед вашей заявкой" not in taken
    assert "Статус изменён" in taken
    assert "сверилась с банком" in taken
    assert "<span data-volatile>" in taken


def test_polled_blocks_do_not_dim_or_repaint_when_nothing_changed() -> None:
    web = Path(__file__).parents[1] / "src/app/web/static"
    css = (web / "app.css").read_text()
    script = (web / "app.js").read_text()
    assert '.htmx-request:not([hx-trigger*="every"])' in css
    assert "shouldSwap = false" in script


def test_decision_label_tells_who_decided() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    world.decide_in_background()
    page = browser.client.get(f"/applications/{application}").text
    assert "Решено системой" in page
    assert "Решено специалистом банка" not in page


def test_officer_decision_is_labelled_as_made_by_a_specialist() -> None:
    world = World()
    first, _second = two_waiting(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, first)
    raw = RawDecision(outcome="approve", note="Условия подходят", amount="", term="")
    assert isinstance(
        decide_application(world.rt, officer, first, parse_officer_decision(raw)), Moved
    )
    page = client_page(world, first, "client0@example.ru")
    assert "Решено специалистом банка" in page
    assert "Решено системой" not in page
    assert "Условия подходят" in page


def test_manual_mode_never_says_decided_by_system() -> None:
    world = World(extended_process=False)
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    world.decide_in_background()
    page = browser.client.get(f"/applications/{application}").text
    assert "Решено системой" not in page


def test_updates_mark_counts_changed_applications_and_clears_on_open() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    assert browser.client.get(f"/applications/{application}").status_code == 200
    quiet = browser.client.get("/updates").text
    assert 'data-count="0"' in quiet
    assert 'class="bell"' in quiet
    assert "bell-badge" not in quiet
    world.decide_in_background()
    changed = browser.client.get("/updates").text
    assert 'data-count="1"' in changed
    assert "bell-badge" in changed
    assert "Есть обновления по заявкам: 1" in changed
    browser.client.get(f"/applications/{application}")
    assert 'data-count="0"' in browser.client.get("/updates").text


def test_updated_application_is_marked_in_the_list_until_opened() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    assert browser.client.get(f"/applications/{application}").status_code == 200
    assert "is-fresh" not in browser.client.get("/applications").text
    world.decide_in_background()
    for path in ("/applications", "/cabinet"):
        page = browser.client.get(path).text
        assert "is-fresh" in page
        assert "Обновлено" in page
    browser.client.get(f"/applications/{application}")
    assert "is-fresh" not in browser.client.get("/applications").text


def test_taking_into_work_does_not_raise_the_updates_mark() -> None:
    world = World()
    first, _second = two_waiting(world)
    browser = Browser(world)
    assert browser.login("client0@example.ru").status_code == 303
    browser.client.get(f"/applications/{first}")
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, first)
    assert 'data-count="0"' in browser.client.get("/updates").text


def test_client_history_shows_only_the_closed_list_of_actions() -> None:
    world = World()
    first, _second = two_waiting(world)
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, first)
    release_application(world.rt, officer, first)
    page = client_page(world, first, "client0@example.ru")
    assert "История заявки" in page
    assert "Заявка подана" in page
    assert "Заявка передана на рассмотрение" in page
    history = page.split('class="card history"', 1)[1].split("</section>", 1)[0]
    for hidden in ("Нет кредитной истории", "в работу", "очередь", "Система"):
        assert hidden not in history


def test_officer_opening_the_card_is_in_client_history_once_per_fifteen_minutes() -> None:
    world = World()
    first, _second = two_waiting(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "viewer@example.ru")
    officer.client.get(f"/bank/applications/{first}")
    world.clock.advance(timedelta(minutes=5))
    officer.client.get(f"/bank/applications/{first}")
    page = client_page(world, first, "client0@example.ru")
    assert page.count("Сотрудник банка открыл заявку") == 1
    assert "viewer@example.ru" not in page
    assert "Сотрудникова" not in page
    world.clock.advance(timedelta(minutes=20))
    officer.client.get(f"/bank/applications/{first}")
    assert (
        client_page(world, first, "client0@example.ru").count("Сотрудник банка открыл заявку") == 2
    )


def test_irreversible_actions_are_marked_for_a_confirmation_dialog() -> None:
    world = World()
    first, _second = two_waiting(world)
    waiting = client_page(world, first, "client0@example.ru")
    assert f'action="/applications/{first}/withdraw"' in waiting
    withdraw_form = waiting.split(f'action="/applications/{first}/withdraw"', 1)[1].split(">", 1)[0]
    assert "data-confirm=" in withdraw_form
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, first)
    raw = RawDecision(outcome="counter", note="Меньше сумма", amount="300000", term="24")
    assert isinstance(
        decide_application(world.rt, officer, first, parse_officer_decision(raw)), Moved
    )
    offered = client_page(world, first, "client0@example.ru")
    decline = offered.split(f'action="/applications/{first}/offer/decline"', 1)[1].split(">", 1)[0]
    assert "data-confirm=" in decline


def test_contract_signing_asks_for_confirmation() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    world.decide_in_background()
    page = browser.client.get(f"/applications/{application}/contract").text
    sign_form = page.split(f'action="/applications/{application}/sign"', 1)[1].split(">", 1)[0]
    assert "data-confirm=" in sign_form


def test_toast_after_an_action_is_shown_once_from_the_closed_list() -> None:
    world = World()
    browser, company = onboarded(world)
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": world.ids.new_token(),
        },
    )
    page = browser.client.get(browser.location(response))
    assert 'class="toast"' in page.text
    assert "Заявка подана" in page.text
    assert 'class="toast"' not in browser.client.get(browser.location(response)).text


def test_unknown_toast_value_is_ignored() -> None:
    world = World()
    browser, _company = onboarded(world)
    browser.client.cookies.set("toast", "<script>alert(1)</script>")
    assert 'class="toast"' not in browser.client.get("/cabinet").text


def test_company_form_explains_why_each_field_is_asked() -> None:
    world = World()
    browser, company = onboarded(world)
    page = browser.client.get(f"/companies/{company}").text
    assert page.count('class="why"') >= 8
    assert "Зачем:" not in page


def test_loading_registry_shows_placeholder_of_the_same_shape() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = browser.client.get(f"/companies/{company}").text
    assert 'aria-busy="true"' in page


def test_demo_mode_draws_no_hint_frames() -> None:
    shown = signed_in(World(ops=OpsConfig(demo_tools=True))).client.get("/cabinet").text
    assert "show-hints" not in shown
    css = (Path(__file__).parents[1] / "src/app/web/static/app.css").read_text()
    assert "show-hints" not in css
    assert "dashed var(--amber)" not in css


def test_styles_respect_reduced_motion() -> None:
    css = (Path(__file__).parents[1] / "src/app/web/static/app.css").read_text()
    assert "prefers-reduced-motion: reduce" in css


def test_no_page_carries_hint_marks() -> None:
    world = World()
    applicant, company = onboarded(world)
    first, _second = two_waiting(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "hints@example.ru")
    pages = [
        officer.client.get(f"/bank/applications/{first}").text,
        officer.client.get("/bank/system").text,
        client_page(world, first, "client0@example.ru"),
        applicant.client.get(f"/companies/{company}/offers?amount=5000000&term=6").text,
        applicant.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text,
    ]
    assert all("data-hint" not in page for page in pages)


def test_application_page_shows_what_the_terms_mean_for_the_business() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    page = browser.client.get(f"/applications/{application}").text
    assert MEANING in page
    assert "среднемесячной выручки" in page


def test_waiting_page_names_no_automation_limit_of_any_product() -> None:
    world = World()
    browser, company = onboarded(world)
    # Запрошенная сумма не совпадает ни с одним лимитом каталога: 1 200 000 ₽.
    application = submit(world, browser, company, amount="1200000")
    page = browser.client.get(f"/applications/{application}").text.replace(" ", " ")
    assert "30%" not in page
    assert "лимит" not in page.lower()
    for item in world.rt.products:
        limit = f"{int(item.auto_approve_limit.amount):,}".replace(",", " ")
        assert f"{limit} ₽" not in page, item.code


def test_status_and_updates_poll_at_the_promised_pace() -> None:
    world = World()
    browser, company = onboarded(world)
    application = submit(world, browser, company)
    page = browser.client.get(f"/applications/{application}").text
    assert 'hx-trigger="every 2s"' in page
    assert 'hx-trigger="load, every 15s"' in page
    assert 'hx-trigger="every 15s"' in browser.client.get("/updates").text


def test_history_hides_internal_reasons_support_actions_and_demo_faults() -> None:
    world = World()
    first, _second = two_waiting(world)
    stored = world.application(first)
    hidden = (
        AuditDraft(
            action=AuditAction.STUCK_HANDED_OVER,
            summary="Передана по таймауту",
            reason="секретная причина сторожа",
            application_id=first,
            company_id=stored.company_id,
        ),
        AuditDraft(
            action=AuditAction.DEMO_FAULT_CHANGED,
            summary="Реестр выключен",
            application_id=first,
            company_id=stored.company_id,
        ),
        AuditDraft(
            action=AuditAction.TICKET_TAKEN,
            summary="Поддержка взяла обращение",
            application_id=first,
            company_id=stored.company_id,
        ),
    )
    with world.storage.transaction() as repos:
        for draft in hidden:
            write_audit(repos, world.ids, world.clock.now(), SYSTEM, draft)
    page = client_page(world, first, "client0@example.ru")
    history = page.split('class="card history"', 1)[1].split("</section>", 1)[0]
    for text in ("секретная причина", "Реестр выключен", "Поддержка взяла", "Нет кредитной"):
        assert text not in history


def test_decision_and_message_show_their_toasts() -> None:
    world = World()
    first, _second = two_waiting(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "toaster@example.ru")
    card = f"/bank/applications/{first}"
    officer.post(f"{card}/take", card)
    saved = officer.post(
        f"{card}/decision", card, outcome="approve", note="Одобряем", amount="", term=""
    )
    assert "Решение сохранено" in officer.client.get(officer.location(saved)).text
    client = Browser(world)
    assert client.login("client0@example.ru").status_code == 303
    opened = client.post("/support", "/support", topic="question", subject="", text="Вопрос")
    assert "Сообщение отправлено" in client.client.get(client.location(opened)).text


def test_pending_access_request_is_visible_in_the_cabinet_with_a_way_out() -> None:
    world = World()
    owner = world.register("owner@example.ru")
    world.onboard(owner)
    asker = signed_in(world, "asker@example.ru")
    response = asker.post("/companies/request-access", "/companies/new", inn=LLC_INN.value)
    assert response.status_code in {200, 303}
    cabinet = asker.client.get("/cabinet").text
    assert "Запрос доступа отправлен" in cabinet
    assert LLC_INN.value in cabinet
    assert 'href="/support"' in cabinet


def online_text(world: World, email: str = "anna@example.ru") -> str:
    client = Browser(world)
    if client.login(email).status_code != 303:
        assert client.register(email).status_code == 303
    page: str = client.client.get("/support").text
    return page


def test_client_sees_that_nobody_is_on_the_line_and_the_message_will_be_saved() -> None:
    text = online_text(World())
    assert 'data-presence="0"' in text
    assert "никого нет на связи" in text
    assert "сообщение сохранится" in text


def test_client_sees_how_many_support_staff_are_on_the_line_without_names() -> None:
    world = World()
    first = staff_browser(world, UserRole.SUPPORT, "support-a@example.ru")
    first.client.get("/bank/support")
    one = online_text(world)
    assert "Сейчас на связи: 1 сотрудник поддержки" in one
    second = staff_browser(world, UserRole.SUPPORT, "support-b@example.ru")
    second.client.get("/bank/support")
    two = online_text(world, "other@example.ru")
    assert "Сейчас на связи: 2 сотрудника поддержки" in two
    assert "support-a" not in two
    assert "Сотрудникова" not in two


def test_staff_who_stopped_calling_the_server_leave_the_count_after_two_minutes() -> None:
    world = World()
    staff_browser(world, UserRole.SUPPORT, "support-c@example.ru").client.get("/bank/support")
    assert 'data-presence="1"' in online_text(world)
    world.clock.advance(timedelta(minutes=3))
    assert 'data-presence="0"' in online_text(world)


def test_officers_and_clients_are_not_counted_as_support() -> None:
    world = World()
    staff_browser(world, UserRole.CREDIT_OFFICER, "officer-p@example.ru").client.get(
        "/bank/applications"
    )
    assert 'data-presence="0"' in online_text(world)


def test_chat_fragment_carries_the_presence_line_and_staff_do_not_see_it() -> None:
    world = World()
    first, _second = two_waiting(world)
    staff = staff_browser(world, UserRole.SUPPORT, "support-d@example.ru")
    staff.client.get("/bank/support")
    client = Browser(world)
    assert client.login("client0@example.ru").status_code == 303
    opened = client.post("/support", "/support", topic="question", subject="", text="Вопрос")
    chat = client.location(opened) + "/chat"
    assert 'data-presence="1"' in client.client.get(chat).text
    assert first is not None
    assert "data-presence" not in staff.client.get("/bank/support").text


def test_submitting_an_application_asks_for_confirmation_with_the_terms() -> None:
    world = World()
    browser, company = onboarded(world)
    page = browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text
    form = page.split(f'action="/companies/{company}/applications"', 1)[1].split(">", 1)[0]
    assert "data-confirm=" in form
    assert "Подать заявку?" in form
    assert "1\u00a0000\u00a0000" in form


def test_legal_page_is_public_and_linked_from_registration_and_footer() -> None:
    world = World()
    anonymous = Browser(world).client
    legal = anonymous.get("/legal")
    assert legal.status_code == 200
    for heading in (
        "Кто оператор",
        "Какие данные вы вводите",
        "Согласие на запрос кредитной истории",
    ):
        assert heading in legal.text
    assert 'href="/legal"' in anonymous.get("/register").text
    assert 'href="/legal"' in anonymous.get("/login").text


def test_brand_is_gamma_bank_on_every_kind_of_page() -> None:
    world = World()
    browser, _company = onboarded(world)
    for path in ("/login", "/cabinet", "/legal", "/support"):
        page = browser.client.get(path).text
        assert "Гамма кредитование" in page
        assert 'class="brand-mark"' in page
        header = page.split("</header>", 1)[0]
        assert "Альфа Шанс" not in header


def test_company_page_shows_which_step_of_five_the_client_is_on() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    early = browser.client.get(f"/companies/{company}").text
    assert 'data-current="1"' in early
    assert "Шаг 1 из 5" in early
    ready_browser, ready_company = onboarded(World())
    ready = ready_browser.client.get(f"/companies/{ready_company}").text
    assert 'data-current="5"' in ready
    assert "всё готово к подаче заявки" in ready
    for anchor in ("step-details", "step-consent", "step-finance", "step-offers"):
        assert f'id="{anchor}"' in ready


def test_login_page_lists_demo_accounts_only_in_demo_mode() -> None:
    shown = Browser(World(ops=OpsConfig(demo_tools=True))).client.get("/login").text
    hidden = Browser(World(ops=OpsConfig(demo_tools=False))).client.get("/login").text
    for email in ("anna@example.ru", "credit@example.ru", "support@example.ru"):
        assert email in shown
        assert email not in hidden
    assert "example-demo-password" in shown
    assert "example-demo-password" not in hidden


def test_form_hints_are_friendly_notes_not_labelled_reasons() -> None:
    world = World()
    browser, company = onboarded(world)
    page = browser.client.get(f"/companies/{company}").text
    assert 'role="note"' in page
    assert "Зачем:" not in page
