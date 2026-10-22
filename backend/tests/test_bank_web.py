"""Страницы после подачи заявки: клиент, кредитный специалист, поддержка (REQ-FUN-005, 017, 018,
019, REQ-QLT-007, 009, 011, 012). Каждая сторона ходит своим «браузером» по одной системе."""

import re
from uuid import UUID

from browser import Browser
from test_web import finished_path, open_company, signed_in
from world import LLC_INN, World, llc_record, no_history

from app.domain.dossier import UserRole
from app.domain.identity import parse_inn, with_checksum

APPLICATION_URL = re.compile(r"/applications/([0-9a-f-]{36})$")
TICKET_URL = re.compile(r"/support/([0-9a-f-]{36})$")
NEW_INN = parse_inn(with_checksum("770812346"))
PDF = b"%PDF-1.4 synthetic certificate"
OFFICER = "officer@example.ru"
SUPPORT = "support@example.ru"


def staff_browser(world: World, role: UserRole, email: str) -> Browser:
    world.staff(role, email)
    browser = Browser(world)
    response = browser.login(email)
    assert response.status_code == 303
    return browser


def submit(world: World, browser: Browser, company: UUID, amount: str = "1000000") -> UUID:
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": "working-capital",
            "amount": amount,
            "term": "24",
            "request_key": world.ids.new_token(),
        },
    )
    assert response.status_code == 303, response.text
    found = APPLICATION_URL.search(browser.location(response))
    assert found is not None
    return UUID(found.group(1))


def manual_case(world: World) -> tuple[Browser, UUID]:
    """Компания без кредитной истории: заявка уходит специалисту."""
    world.registry.replies[NEW_INN.value] = llc_record()
    world.bureau.replies[NEW_INN.value] = no_history()
    browser = signed_in(world)
    company = open_company(browser, NEW_INN.value)
    page = f"/companies/{company}"
    world.run_worker()
    browser.post(f"{page}/confirm", page)
    browser.post(
        f"{page}/details", page, role="director", city="Казань", employees="5", tax_system="osno"
    )
    browser.post(f"{page}/consent", page, decision="give")
    world.run_worker()
    browser.post(
        f"{page}/finance",
        page,
        revenue_12m="24000000",
        revenue_previous_12m="",
        has_tax_debt="no",
        has_loans="no",
        monthly_payments="0",
        debt_balance="0",
    )
    application = submit(world, browser, company)
    world.decide_in_background()
    return browser, application


def test_staff_login_opens_workplace_and_client_pages_are_closed() -> None:
    world = World()
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    assert officer.client.get("/cabinet").headers["location"] == "/bank/applications"
    client = signed_in(world)
    assert client.client.get("/bank/applications").status_code == 403
    assert client.client.get("/bank/audit").status_code == 403


def test_waiting_status_has_no_zero_percent_and_polls() -> None:
    world = World()
    browser, company = finished_path(world)
    application = submit(world, browser, company)
    page = browser.client.get(f"/applications/{application}").text
    assert "Рассчитываем вероятность одобрения" in page
    assert "0%" not in page
    assert f'hx-get="/applications/{application}/status"' in page


def test_full_path_to_disbursement() -> None:
    world = World()
    browser, company = finished_path(world)
    application = submit(world, browser, company)
    world.decide_in_background()
    page = browser.client.get(f"/applications/{application}").text
    assert "Одобрена" in page
    assert "Перейти к оформлению" in page
    assert "hx-trigger" not in page.split('id="application-status"')[1].split(">")[0]
    contract = f"/applications/{application}/contract"
    assert "Кредитный договор" in browser.client.get(contract).text
    refused = browser.post(f"/applications/{application}/sign", contract)
    assert refused.status_code == 400
    assert (
        browser.post(f"/applications/{application}/sign", contract, agree="on").status_code == 303
    )
    assert "Договор подписан" in browser.client.get(f"/applications/{application}").text
    world.decide_in_background()
    assert "Кредит выдан" in browser.client.get(f"/applications/{application}").text


def test_officer_counter_offer_reaches_client_who_accepts() -> None:
    world = World()
    client, application = manual_case(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    queue = officer.client.get("/bank/applications").text
    assert str(application) in queue
    card = f"/bank/applications/{application}"
    assert "Нет кредитной истории" in officer.client.get(card).text
    assert officer.post(f"{card}/take", card).status_code == 303
    client_view = client.client.get(f"/applications/{application}").text
    assert "Ручное" not in client_view
    assert "В обработке" in client_view
    response = officer.post(
        f"{card}/decision",
        card,
        outcome="counter",
        amount="600000",
        term="24",
        note="Для начала предлагаем меньшую сумму.",
    )
    assert response.status_code == 303
    page = client.client.get(f"/applications/{application}").text
    assert "Банк предлагает" in page
    assert "Для начала предлагаем меньшую сумму." in page
    client.post(f"/applications/{application}/offer/accept", f"/applications/{application}")
    assert "Одобрена" in client.client.get(f"/applications/{application}").text
    history = officer.client.get(card).text
    assert "Клиент принял условия" in history


def test_officer_rejection_without_note_is_explained() -> None:
    world = World()
    _client, application = manual_case(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    card = f"/bank/applications/{application}"
    officer.post(f"{card}/take", card)
    response = officer.post(f"{card}/decision", card, outcome="reject", note="")
    assert response.status_code == 409
    assert "основание решения" in response.text
    approval = officer.post(f"{card}/decision", card, outcome="approve", note=" ")
    assert approval.status_code == 409


def test_support_cannot_open_officer_pages() -> None:
    world = World()
    _client, application = manual_case(world)
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    assert support.client.get(f"/bank/applications/{application}").status_code == 403
    page = "/bank/support"
    response = support.client.post(
        f"/bank/applications/{application}/decision",
        data={"csrf": support.csrf(page), "outcome": "approve", "note": ""},
    )
    assert response.status_code == 403


def open_ticket_with_file(browser: Browser) -> UUID:
    response = browser.client.post(
        "/support",
        data={
            "csrf": browser.csrf("/support"),
            "topic": "name_correction",
            "subject": "Сменила фамилию",
            "text": "Прошу исправить фамилию.",
        },
        files={"file": ("свидетельство.pdf", PDF, "application/pdf")},
    )
    assert response.status_code == 303, response.text
    found = TICKET_URL.search(browser.location(response))
    assert found is not None
    return UUID(found.group(1))


def test_chat_with_file_and_reply() -> None:
    world = World()
    client = signed_in(world)
    ticket = open_ticket_with_file(client)
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    assert "Сменила фамилию" in support.client.get("/bank/support").text
    page = f"/bank/support/{ticket}"
    support.post(f"{page}/take", page)
    reply = support.client.post(
        f"{page}/messages",
        data={"csrf": support.csrf(page), "text": "Документ получили, проверяем."},
    )
    assert reply.status_code == 303
    chat = client.client.get(f"/support/{ticket}/chat").text
    assert "Документ получили, проверяем." in chat
    link = re.search(r'href="(/attachments/[0-9a-f-]{36})"', chat)
    assert link is not None
    download = client.client.get(link.group(1))
    assert download.content == PDF
    assert download.headers["content-disposition"].startswith("attachment;")
    stranger = signed_in(world, "boris@example.ru")
    assert stranger.client.get(link.group(1)).status_code == 404
    assert stranger.client.get(f"/support/{ticket}").status_code == 404


def test_wrong_file_type_is_rejected_on_page() -> None:
    world = World()
    client = signed_in(world)
    response = client.client.post(
        "/support",
        data={"csrf": client.csrf("/support"), "topic": "question", "text": "Вопрос"},
        files={"file": ("virus.pdf", b"MZ fake", "application/pdf")},
    )
    assert response.status_code == 400
    assert "Подходят только PDF, PNG и JPEG" in response.text


def test_name_correction_form_updates_client_name() -> None:
    world = World()
    client = signed_in(world)
    ticket = open_ticket_with_file(client)
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    page = f"/bank/support/{ticket}"
    support.post(f"{page}/take", page)
    response = support.post(
        f"{page}/name",
        page,
        last_name="Петрова",
        first_name="Анна",
        patronymic="Сергеевна",
        reason="Свидетельство о браке в переписке",
    )
    assert response.status_code == 303
    assert "Петрова Анна Сергеевна" in client.client.get("/cabinet").text
    audit = support.client.get("/bank/audit").text
    assert "Исправлено ФИО" in audit


def test_access_request_through_pages() -> None:
    world = World()
    owner, company = finished_path(world)
    colleague = signed_in(world, "boris@example.ru")
    taken = colleague.post("/companies/new", "/companies/new", inn=LLC_INN.value)
    assert taken.status_code == 409
    assert "Запросить доступ" in taken.text
    sent = colleague.post("/companies/request-access", "/companies/new", inn=LLC_INN.value)
    assert "Запрос доступа отправлен" in sent.text
    page = f"/companies/{company}"
    assert "запросил доступ" in owner.client.get(page).text
    member_id = world.tables.users[-1].id
    owner.post(f"{page}/members/{member_id}/grant", page)
    assert colleague.client.get(page).status_code == 200
    assert "Вы участник компании" in colleague.client.get(page).text


def test_audit_lists_decisions_for_staff() -> None:
    world = World()
    manual_case(world)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    audit = officer.client.get("/bank/audit").text
    assert "Заявка подана" in audit
    assert "Автоматическое решение" in audit
