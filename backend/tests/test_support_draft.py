"""Черновик ответа поддержки: docs/features/support-draft/spec.md (REQ-FUN-017, REQ-FUN-005,
REQ-FUN-021).

Фразы взяты из раздела 2 спецификации дословно; суммы через `format_money`. Проверяется вхождение
фраз и их порядок, а не точный общий текст: части черновика могут разделяться пробелом или
переводом строки.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from html import unescape
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from browser import Browser
from test_bank_web import open_ticket_with_file, staff_browser
from test_web import signed_in
from world import PASSWORD, World, bad_bureau, good_bureau, llc_record, no_history

from app.application.accounts import Password, Registered, RegistrationData, register_user
from app.application.lifecycle import Acknowledgement, sign_contract, withdraw_application
from app.application.review import (
    OfficerDecision,
    OfficerOutcome,
    decide_application,
    take_application,
)
from app.application.support import (
    NewTicket,
    TicketSaved,
    Upload,
    close_ticket,
    open_ticket,
    post_message,
    support_draft,
    take_ticket,
)
from app.domain.credit import Application, ApplicationStatus, Terms
from app.domain.dossier import User, UserRole
from app.domain.identity import (
    parse_email,
    parse_inn,
    parse_person_name,
    parse_phone,
    with_checksum,
)
from app.domain.money import Money, TermMonths
from app.domain.support import TicketTopic
from app.logic.drafts import DraftContext, compose_draft
from app.logic.formatting import format_money
from app.web.support_routes import PREFILL_LIMIT

# --- фразы раздела 2 спецификации ----------------------------------------------

CLOSING = "Если остались вопросы — пишите здесь же."
DOCUMENT_RECEIVED = (
    "Спасибо, документ получили. Проверим его и исправим ФИО в кабинете; данные реестра и бюро "
    "при этом не меняются."
)
DOCUMENT_NEEDED = (
    "Чтобы исправить ФИО, приложите, пожалуйста, в этот чат скан или фото документа: "
    "свидетельства о браке или паспорта."
)
REQUEST_NUMBER = "Спасибо за номер запроса: по нему видно, что произошло. Ваши данные не потеряны."
NO_APPLICATIONS = (
    "Подать заявку можно со страницы компании: когда данные готовы, там есть кнопка "
    "«Подобрать продукт»."
)
HIDDEN_WORDS = ("порог", "лимит автоматического", "30%")

REQUEST_ID = "0f8e2c1a-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
COMPANY = "ООО «Ромашка»"
AMOUNT = Money(amount=Decimal(1_500_000))
OFFER_AMOUNT = Money(amount=Decimal(600_000))
MOMENT = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
HIDDEN_REASON = "Долговая нагрузка выше порога 30%, лимит автоматического решения превышен"

PDF = b"%PDF-1.4 synthetic marriage certificate"
SUPPORT = "support@example.ru"
OTHER_SUPPORT = "second@example.ru"
OFFICER = "officer@example.ru"
DRAFT_HEADING = "Черновик ответа"
INSERT_BUTTON = "Вставить в ответ"
INSERT_LINK = re.compile(r"<a\b[^>]*\bdata-draft-insert\b[^>]*>", re.DOTALL)
HREF = re.compile(r'href="([^"]*)"')
TEXTAREA = re.compile(r'<textarea\b[^>]*\bid="text"[^>]*>(.*?)</textarea>', re.DOTALL)

SECOND_INN = parse_inn(with_checksum("770812346"))
NO_HISTORY_INN = parse_inn(with_checksum("770812349"))
BAD_INN = parse_inn(with_checksum("770812347"))
READ = Acknowledgement(read_terms=True)


def money_text(money: Money) -> str:
    return format_money(money)


def processing_phrase(amount: Money, company: str) -> str:
    return (
        f"Заявка на {money_text(amount)} по компании «{company}» обрабатывается: решение появится "
        "на странице заявки, обновлять её не нужно."
    )


def review_phrase(amount: Money, company: str) -> str:
    return (
        f"Заявка на {money_text(amount)} по компании «{company}» у кредитного специалиста. "
        "Решение придёт на страницу заявки."
    )


def counter_phrase(amount: Money) -> str:
    return (
        f"По заявке на {money_text(amount)} банк предложил другие условия: их можно принять или "
        "отклонить на странице заявки."
    )


def approved_phrase(amount: Money) -> str:
    return (
        f"Заявка на {money_text(amount)} одобрена. Осталось подписать договор на странице заявки."
    )


def rejected_phrase(amount: Money) -> str:
    return (
        f"По заявке на {money_text(amount)} банк отказал. На странице заявки есть план: что можно "
        "изменить, чтобы подать снова."
    )


def signed_phrase(amount: Money) -> str:
    return (
        f"Договор по заявке на {money_text(amount)} подписан, средства перечисляются на счёт "
        "компании."
    )


def disbursed_phrase(amount: Money) -> str:
    return (
        f"Договор по заявке на {money_text(amount)} подписан, средства перечислены на счёт "
        "компании."
    )


def withdrawn_phrase(amount: Money) -> str:
    return f"Заявка на {money_text(amount)} отозвана: новую можно подать со страницы компании."


PHRASES: dict[ApplicationStatus, Callable[[Money, str], str]] = {
    ApplicationStatus.IN_PROCESSING: processing_phrase,
    ApplicationStatus.MANUAL_REVIEW: review_phrase,
    ApplicationStatus.COUNTER_OFFER: lambda amount, _company: counter_phrase(amount),
    ApplicationStatus.APPROVED: lambda amount, _company: approved_phrase(amount),
    ApplicationStatus.REJECTED: lambda amount, _company: rejected_phrase(amount),
    ApplicationStatus.SIGNED: lambda amount, _company: signed_phrase(amount),
    ApplicationStatus.DISBURSED: lambda amount, _company: disbursed_phrase(amount),
    ApplicationStatus.WITHDRAWN: lambda amount, _company: withdrawn_phrase(amount),
}


# --- помощники модульных тестов --------------------------------------------------


def application(status: ApplicationStatus, amount: Money = AMOUNT) -> Application:
    """Заявка в нужном состоянии; во внутренних причинах лежат скрытые пороги банка."""
    offer = None
    if status is ApplicationStatus.COUNTER_OFFER:
        offer = Terms(
            amount=OFFER_AMOUNT,
            term=TermMonths(value=24),
            annual_rate=Decimal(21),
            monthly_payment=Money(amount=Decimal(31_000)),
        )
    return Application(
        id=UUID("11111111-2222-4333-8444-555555555555"),
        company_id=UUID("66666666-7777-4888-8999-000000000000"),
        created_by=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        product_code="working-capital",
        amount=amount,
        term=TermMonths(value=24),
        annual_rate=Decimal(19),
        monthly_payment=Money(amount=Decimal(75_000)),
        risk_points=55,
        risk_reasons=(HIDDEN_REASON,),
        snapshot=(),
        status=status,
        request_key="draft-test-key",
        created_at=MOMENT,
        updated_at=MOMENT,
        offer=offer,
    )


def context(  # noqa: PLR0913 — у контекста черновика семь полей, тест задаёт любое из них
    *,
    first_name: str = "Анна",
    patronymic: str | None = "Сергеевна",
    topic: TicketTopic = TicketTopic.QUESTION,
    client_attached_file: bool = False,
    last_client_text: str = "Подскажите, что с заявкой?",
    case: Application | None = None,
    company_title: str | None = None,
) -> DraftContext:
    return DraftContext(
        first_name=first_name,
        patronymic=patronymic,
        topic=topic,
        client_attached_file=client_attached_file,
        last_client_text=last_client_text,
        application=case,
        company_title=company_title,
    )


def with_application(status: ApplicationStatus, amount: Money = AMOUNT) -> DraftContext:
    return context(case=application(status, amount), company_title=COMPANY)


def assert_no_hidden_words(draft: str) -> None:
    lowered = draft.lower()
    for word in HIDDEN_WORDS:
        assert word not in lowered, word


# --- REQ-FUN-017: приветствие ----------------------------------------------------


def test_req_fun_017_greeting_with_patronymic() -> None:
    draft = compose_draft(context(first_name="Анна", patronymic="Сергеевна"))
    assert draft.startswith("Здравствуйте, Анна Сергеевна!")


def test_req_fun_017_greeting_without_patronymic_has_only_first_name() -> None:
    draft = compose_draft(context(first_name="Борис", patronymic=None))
    assert draft.startswith("Здравствуйте, Борис!")
    assert "None" not in draft


def test_req_fun_017_draft_ends_with_closing_phrase() -> None:
    for case in (context(), with_application(ApplicationStatus.APPROVED)):
        assert compose_draft(case).rstrip().endswith(CLOSING)


def test_req_fun_017_parts_go_in_order_greeting_topic_application_closing() -> None:
    draft = compose_draft(
        context(
            topic=TicketTopic.NAME_CORRECTION,
            client_attached_file=True,
            case=application(ApplicationStatus.APPROVED),
            company_title=COMPANY,
        )
    )
    positions = [
        draft.index("Здравствуйте, Анна Сергеевна!"),
        draft.index(DOCUMENT_RECEIVED),
        draft.index(approved_phrase(AMOUNT)),
        draft.index(CLOSING),
    ]
    assert positions == sorted(positions)


# --- REQ-FUN-005, REQ-FUN-021: фраза по состоянию заявки ---------------------------


@pytest.mark.parametrize("status", list(ApplicationStatus))
def test_req_fun_005_phrase_for_each_application_status(status: ApplicationStatus) -> None:
    draft = compose_draft(with_application(status))
    assert PHRASES[status](AMOUNT, COMPANY) in draft
    assert NO_APPLICATIONS not in draft


@pytest.mark.parametrize("status", list(ApplicationStatus))
def test_req_fun_005_only_the_phrase_of_its_own_status(status: ApplicationStatus) -> None:
    draft = compose_draft(with_application(status))
    others = [build(AMOUNT, COMPANY) for other, build in PHRASES.items() if other is not status]
    assert all(phrase not in draft for phrase in others)


def test_req_fun_005_amount_is_the_application_amount_with_kopecks() -> None:
    amount = Money(amount=Decimal("1234567.50"))
    draft = compose_draft(with_application(ApplicationStatus.APPROVED, amount))
    assert approved_phrase(amount) in draft
    assert approved_phrase(AMOUNT) not in draft


def test_req_fun_005_counter_offer_names_the_requested_amount() -> None:
    draft = compose_draft(with_application(ApplicationStatus.COUNTER_OFFER))
    assert counter_phrase(AMOUNT) in draft
    assert counter_phrase(OFFER_AMOUNT) not in draft


def test_req_fun_005_signed_and_disbursed_differ_in_one_word() -> None:
    signed = compose_draft(with_application(ApplicationStatus.SIGNED))
    disbursed = compose_draft(with_application(ApplicationStatus.DISBURSED))
    assert "перечисляются" in signed
    assert "перечислены" not in signed
    assert "перечислены" in disbursed
    assert "перечисляются" not in disbursed


def test_req_fun_005_company_title_is_named_while_application_is_open() -> None:
    other = "ИП Петров"
    for status in (ApplicationStatus.IN_PROCESSING, ApplicationStatus.MANUAL_REVIEW):
        draft = compose_draft(context(case=application(status), company_title=other))
        assert PHRASES[status](AMOUNT, other) in draft
        assert COMPANY not in draft


def test_req_fun_005_no_applications_points_to_company_page() -> None:
    draft = compose_draft(context(case=None, company_title=None))
    assert NO_APPLICATIONS in draft
    assert "Заявка на" not in draft
    assert "По заявке на" not in draft


# --- REQ-FUN-017: тема «исправление ФИО» -----------------------------------------


def test_req_fun_017_name_correction_with_file_thanks_for_document() -> None:
    draft = compose_draft(context(topic=TicketTopic.NAME_CORRECTION, client_attached_file=True))
    assert DOCUMENT_RECEIVED in draft
    assert DOCUMENT_NEEDED not in draft


def test_req_fun_017_name_correction_without_file_asks_for_document() -> None:
    draft = compose_draft(context(topic=TicketTopic.NAME_CORRECTION, client_attached_file=False))
    assert DOCUMENT_NEEDED in draft
    assert DOCUMENT_RECEIVED not in draft


def test_req_fun_017_question_topic_has_no_name_correction_phrases() -> None:
    for attached in (True, False):
        draft = compose_draft(context(topic=TicketTopic.QUESTION, client_attached_file=attached))
        assert DOCUMENT_RECEIVED not in draft
        assert DOCUMENT_NEEDED not in draft


# --- REQ-FUN-017: номер запроса -------------------------------------------------


def test_req_fun_017_request_number_in_last_message_is_acknowledged() -> None:
    text = f"Страница выдала ошибку, номер запроса {REQUEST_ID}. Что делать?"
    assert REQUEST_NUMBER in compose_draft(context(last_client_text=text))


def test_req_fun_017_request_number_alone_is_acknowledged() -> None:
    assert REQUEST_NUMBER in compose_draft(context(last_client_text=REQUEST_ID))


@pytest.mark.parametrize(
    "text",
    [
        "Подскажите, что с заявкой?",
        "",
        "Номер договора 12345678-1234",
        "0f8e2c1a-3b4d-4e5f-8a9b-0c1d2e3f4a5",
        "0f8e2c1a-3b4d-4e5f-8a9b-0c1d2e3f4z5b",
        "0f8e2c1a3b4d4e5f8a9b0c1d2e3f4a5b",
    ],
)
def test_req_fun_017_no_request_number_no_phrase(text: str) -> None:
    assert REQUEST_NUMBER not in compose_draft(context(last_client_text=text))


def test_req_fun_017_request_number_and_name_correction_together() -> None:
    draft = compose_draft(
        context(
            topic=TicketTopic.NAME_CORRECTION,
            client_attached_file=False,
            last_client_text=f"Номер запроса {REQUEST_ID}",
        )
    )
    assert DOCUMENT_NEEDED in draft
    assert REQUEST_NUMBER in draft


# --- REQ-FUN-021: скрытые пороги не попадают в черновик -----------------------------


@pytest.mark.parametrize("status", list(ApplicationStatus))
def test_req_fun_021_no_hidden_thresholds_for_any_status(status: ApplicationStatus) -> None:
    assert_no_hidden_words(compose_draft(with_application(status)))


def test_req_fun_021_client_text_is_not_echoed_into_draft() -> None:
    text = f"Мне сказали про порог 30% и лимит автоматического решения, запрос {REQUEST_ID}"
    draft = compose_draft(
        context(
            topic=TicketTopic.NAME_CORRECTION,
            last_client_text=text,
            case=application(ApplicationStatus.REJECTED),
            company_title=COMPANY,
        )
    )
    assert_no_hidden_words(draft)
    assert REQUEST_NUMBER in draft


def test_req_fun_021_no_hidden_thresholds_without_application() -> None:
    assert_no_hidden_words(compose_draft(context()))


# --- помощники уровня приложения ------------------------------------------------


@pytest.fixture
def world() -> World:
    w = World()
    for inn in (SECOND_INN, NO_HISTORY_INN, BAD_INN):
        w.registry.replies[inn.value] = llc_record()
    w.bureau.replies[SECOND_INN.value] = good_bureau()
    w.bureau.replies[NO_HISTORY_INN.value] = no_history()
    w.bureau.replies[BAD_INN.value] = bad_bureau()
    return w


def ticket(
    world: World,
    client: User,
    *,
    topic: TicketTopic = TicketTopic.QUESTION,
    text: str = "Подскажите, что с заявкой?",
    upload: Upload | None = None,
) -> UUID:
    new = NewTicket(topic=topic, subject="Вопрос", text=text, upload=upload)
    result = open_ticket(world.rt, client, new)
    assert isinstance(result, TicketSaved)
    return result.ticket.id


def taken(
    world: World,
    client: User,
    *,
    topic: TicketTopic = TicketTopic.QUESTION,
    text: str = "Подскажите, что с заявкой?",
    upload: Upload | None = None,
) -> tuple[User, UUID]:
    """Обращение клиента, которое ведёт сотрудник поддержки."""
    ticket_id = ticket(world, client, topic=topic, text=text, upload=upload)
    support = world.staff(UserRole.SUPPORT, SUPPORT)
    assert isinstance(take_ticket(world.rt, support, ticket_id), TicketSaved)
    return support, ticket_id


def draft_of(world: World, support: User, ticket_id: UUID) -> str:
    draft = support_draft(world.rt, support, ticket_id)
    assert draft is not None
    return draft


def register_without_patronymic(world: World) -> User:
    data = RegistrationData(
        email=parse_email("boris@example.ru"),
        password=Password(value=PASSWORD),
        name=parse_person_name("Петров", "Борис", ""),
        phone=parse_phone("+7 900 000-00-01"),
    )
    result = register_user(world.rt, data)
    assert isinstance(result, Registered)
    return result.user


# --- support_draft: кто получает черновик ------------------------------------------


def test_req_fun_017_support_who_leads_open_ticket_gets_draft(world: World) -> None:
    client = world.register()
    support, ticket_id = taken(world, client)
    draft = draft_of(world, support, ticket_id)
    assert draft.startswith("Здравствуйте, Анна Сергеевна!")
    assert draft.rstrip().endswith(CLOSING)


def test_req_fun_017_free_ticket_has_no_draft(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client)
    support = world.staff(UserRole.SUPPORT, SUPPORT)
    assert support_draft(world.rt, support, ticket_id) is None


def test_req_fun_017_ticket_of_another_support_has_no_draft(world: World) -> None:
    client = world.register()
    _first, ticket_id = taken(world, client)
    second = world.staff(UserRole.SUPPORT, OTHER_SUPPORT)
    assert support_draft(world.rt, second, ticket_id) is None


def test_req_fun_017_closed_ticket_has_no_draft(world: World) -> None:
    client = world.register()
    support, ticket_id = taken(world, client)
    assert isinstance(close_ticket(world.rt, support, ticket_id), TicketSaved)
    assert support_draft(world.rt, support, ticket_id) is None


def test_req_fun_017_officer_and_client_get_no_draft(world: World) -> None:
    client = world.register()
    _support, ticket_id = taken(world, client)
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    assert support_draft(world.rt, officer, ticket_id) is None
    assert support_draft(world.rt, client, ticket_id) is None


def test_req_fun_017_client_without_patronymic_is_greeted_by_first_name(world: World) -> None:
    client = register_without_patronymic(world)
    support, ticket_id = taken(world, client)
    assert draft_of(world, support, ticket_id).startswith("Здравствуйте, Борис!")


# --- support_draft: тема, файл и номер запроса из переписки --------------------------


def test_req_fun_017_name_correction_with_file_from_ticket(world: World) -> None:
    client = world.register()
    upload = Upload(filename="свидетельство.pdf", content=PDF)
    support, ticket_id = taken(world, client, topic=TicketTopic.NAME_CORRECTION, upload=upload)
    draft = draft_of(world, support, ticket_id)
    assert DOCUMENT_RECEIVED in draft
    assert DOCUMENT_NEEDED not in draft


def test_req_fun_017_name_correction_without_file_from_ticket(world: World) -> None:
    client = world.register()
    support, ticket_id = taken(world, client, topic=TicketTopic.NAME_CORRECTION)
    draft = draft_of(world, support, ticket_id)
    assert DOCUMENT_NEEDED in draft
    assert DOCUMENT_RECEIVED not in draft


def test_req_fun_017_file_sent_later_in_chat_counts(world: World) -> None:
    client = world.register()
    support, ticket_id = taken(world, client, topic=TicketTopic.NAME_CORRECTION)
    upload = Upload(filename="паспорт.pdf", content=PDF)
    assert isinstance(post_message(world.rt, client, ticket_id, "Прикладываю", upload), TicketSaved)
    assert DOCUMENT_RECEIVED in draft_of(world, support, ticket_id)


def test_req_fun_017_request_number_in_last_client_message(world: World) -> None:
    client = world.register()
    support, ticket_id = taken(world, client, text=f"Ошибка, номер запроса {REQUEST_ID}")
    assert REQUEST_NUMBER in draft_of(world, support, ticket_id)


def test_req_fun_017_staff_reply_after_client_does_not_hide_request_number(world: World) -> None:
    client = world.register()
    support, ticket_id = taken(world, client, text=f"Ошибка, номер запроса {REQUEST_ID}")
    reply = post_message(world.rt, support, ticket_id, "Смотрим.", None)
    assert isinstance(reply, TicketSaved)
    assert REQUEST_NUMBER in draft_of(world, support, ticket_id)


def test_req_fun_017_request_number_only_in_earlier_message_is_not_mentioned(
    world: World,
) -> None:
    client = world.register()
    support, ticket_id = taken(world, client, text=f"Ошибка, номер запроса {REQUEST_ID}")
    world.clock.advance(timedelta(minutes=1))
    later = post_message(world.rt, client, ticket_id, "Уже всё работает, спасибо.", None)
    assert isinstance(later, TicketSaved)
    assert REQUEST_NUMBER not in draft_of(world, support, ticket_id)


# --- support_draft: последняя заявка клиента ---------------------------------------


def test_req_fun_005_client_without_applications(world: World) -> None:
    client = world.register()
    world.onboard(client)
    support, ticket_id = taken(world, client)
    assert NO_APPLICATIONS in draft_of(world, support, ticket_id)


def test_req_fun_005_application_in_processing(world: World) -> None:
    client = world.register()
    case = world.submit(client, world.onboard(client))
    support, ticket_id = taken(world, client)
    draft = draft_of(world, support, ticket_id)
    assert f"Заявка на {money_text(case.amount)} по компании «" in draft
    assert "обрабатывается: решение появится на странице заявки, обновлять её не нужно." in draft
    assert NO_APPLICATIONS not in draft


def test_req_fun_005_application_with_officer(world: World) -> None:
    client = world.register()
    case = world.submit(client, world.onboard(client, NO_HISTORY_INN))
    world.decide_in_background()
    assert world.application(case.id).status is ApplicationStatus.MANUAL_REVIEW
    support, ticket_id = taken(world, client)
    draft = draft_of(world, support, ticket_id)
    assert f"Заявка на {money_text(case.amount)} по компании «" in draft
    assert "у кредитного специалиста. Решение придёт на страницу заявки." in draft


def test_req_fun_005_counter_offer(world: World) -> None:
    client = world.register()
    case = world.submit(client, world.onboard(client, NO_HISTORY_INN))
    world.decide_in_background()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    take_application(world.rt, officer, case.id)
    decision = OfficerDecision(
        outcome=OfficerOutcome.COUNTER,
        note="Для начала предлагаем меньшую сумму.",
        amount=OFFER_AMOUNT,
        term=TermMonths(value=24),
    )
    decide_application(world.rt, officer, case.id, decision)
    assert world.application(case.id).status is ApplicationStatus.COUNTER_OFFER
    support, ticket_id = taken(world, client)
    assert counter_phrase(case.amount) in draft_of(world, support, ticket_id)


def test_req_fun_005_approved_signed_and_disbursed(world: World) -> None:
    client = world.register()
    case = world.submit(client, world.onboard(client))
    world.decide_in_background()
    assert world.application(case.id).status is ApplicationStatus.APPROVED
    support, ticket_id = taken(world, client)
    assert approved_phrase(case.amount) in draft_of(world, support, ticket_id)
    sign_contract(world.rt, client, case.id, READ)
    assert world.application(case.id).status is ApplicationStatus.SIGNED
    assert signed_phrase(case.amount) in draft_of(world, support, ticket_id)
    world.decide_in_background()
    assert world.application(case.id).status is ApplicationStatus.DISBURSED
    assert disbursed_phrase(case.amount) in draft_of(world, support, ticket_id)


def test_req_fun_005_rejected_without_hidden_thresholds(world: World) -> None:
    client = world.register()
    company_id = world.onboard(client, BAD_INN)
    case = world.submit(client, company_id, product="overdraft", amount=500_000, term=12)
    world.decide_in_background()
    assert world.application(case.id).status is ApplicationStatus.REJECTED
    support, ticket_id = taken(world, client)
    draft = draft_of(world, support, ticket_id)
    assert rejected_phrase(case.amount) in draft
    assert_no_hidden_words(draft)


def test_req_fun_005_withdrawn(world: World) -> None:
    client = world.register()
    case = world.submit(client, world.onboard(client))
    withdraw_application(world.rt, client, case.id)
    assert world.application(case.id).status is ApplicationStatus.WITHDRAWN
    support, ticket_id = taken(world, client)
    assert withdrawn_phrase(case.amount) in draft_of(world, support, ticket_id)


@pytest.mark.parametrize("newest_in_second_company", [True, False])
def test_req_fun_005_newest_application_across_all_companies(
    world: World,
    newest_in_second_company: bool,  # noqa: FBT001 — параметр теста, а не флаг поведения
) -> None:
    client = world.register()
    first_company = world.onboard(client)
    second_company = world.onboard(client, SECOND_INN)
    order = (first_company, second_company)
    if not newest_in_second_company:
        order = (second_company, first_company)
    older = world.submit(client, order[0], amount=1_000_000)
    world.clock.advance(timedelta(minutes=5))
    newer = world.submit(client, order[1], amount=1_500_000)
    support, ticket_id = taken(world, client)
    draft = draft_of(world, support, ticket_id)
    assert f"Заявка на {money_text(newer.amount)} по компании «" in draft
    assert money_text(older.amount) not in draft


def test_req_fun_005_application_of_another_client_is_not_used(world: World) -> None:
    # Другое лицо с ФИО, совпадающим с синтетическим реестром: заявка допустима.
    other = world.register("other@example.ru")
    world.submit(other, world.onboard(other))
    client = world.register()
    support, ticket_id = taken(world, client)
    draft = draft_of(world, support, ticket_id)
    assert NO_APPLICATIONS in draft
    assert "Заявка на" not in draft


# --- REQ-FUN-017: черновик ничего не сохраняет ---------------------------------------


def test_req_fun_017_draft_adds_no_messages_and_no_audit(world: World) -> None:
    client = world.register()
    world.submit(client, world.onboard(client))
    support, ticket_id = taken(world, client)
    messages = len(world.tables.messages)
    audit = len(world.tables.audit)
    for _ in range(3):
        draft_of(world, support, ticket_id)
    assert len(world.tables.messages) == messages
    assert len(world.tables.audit) == audit


# --- веб: блок «Черновик ответа» на странице обращения -------------------------------


def web_ticket(world: World) -> tuple[Browser, Browser, UUID]:
    """Клиент открыл обращение с файлом страницами, сотрудник поддержки вошёл в рабочее место."""
    client = signed_in(world)
    ticket_id = open_ticket_with_file(client)
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    return client, support, ticket_id


def take_on_page(support: Browser, ticket_id: UUID) -> str:
    page = f"/bank/support/{ticket_id}"
    assert support.post(f"{page}/take", page).status_code == 303
    return page


def has_draft_block(html: str) -> bool:
    return DRAFT_HEADING in html or INSERT_LINK.search(html) is not None


def insert_href(html: str) -> str:
    tag = INSERT_LINK.search(html)
    assert tag is not None, "нет кнопки с атрибутом data-draft-insert"
    found = HREF.search(tag.group(0))
    assert found is not None, "у кнопки «Вставить в ответ» нет ссылки"
    return unescape(found.group(1))


def textarea_text(html: str) -> str:
    found = TEXTAREA.search(html)
    assert found is not None, 'на странице нет поля <textarea id="text">'
    return unescape(found.group(1))


def staff_user(world: World, email: str) -> User:
    with world.storage.transaction() as repos:
        user = repos.users.find_by_email(parse_email(email))
    assert user is not None
    return user


def test_req_fun_017_page_of_taken_ticket_shows_draft_block() -> None:
    world = World()
    _client, support, ticket_id = web_ticket(world)
    page = take_on_page(support, ticket_id)
    html = support.client.get(page).text
    assert DRAFT_HEADING in html
    assert INSERT_BUTTON in html
    assert INSERT_LINK.search(html) is not None
    assert "Здравствуйте, Анна Сергеевна!" in unescape(html)


def test_req_fun_017_free_ticket_page_has_no_draft_block() -> None:
    world = World()
    _client, support, ticket_id = web_ticket(world)
    response = support.client.get(f"/bank/support/{ticket_id}")
    assert response.status_code == 200
    assert not has_draft_block(response.text)


def test_req_fun_017_ticket_of_another_support_page_has_no_draft_block() -> None:
    world = World()
    _client, first, ticket_id = web_ticket(world)
    take_on_page(first, ticket_id)
    second = staff_browser(world, UserRole.SUPPORT, OTHER_SUPPORT)
    response = second.client.get(f"/bank/support/{ticket_id}")
    assert response.status_code == 200
    assert not has_draft_block(response.text)


def test_req_fun_017_closed_ticket_page_has_no_draft_block() -> None:
    world = World()
    _client, support, ticket_id = web_ticket(world)
    page = take_on_page(support, ticket_id)
    assert support.post(f"{page}/close", page).status_code == 303
    response = support.client.get(page)
    assert response.status_code == 200
    assert not has_draft_block(response.text)


def test_req_fun_017_client_never_sees_draft_block() -> None:
    world = World()
    client, support, ticket_id = web_ticket(world)
    take_on_page(support, ticket_id)
    for path in (f"/support/{ticket_id}", f"/support/{ticket_id}/chat"):
        response = client.client.get(path)
        assert response.status_code == 200
        assert not has_draft_block(response.text)
        assert DOCUMENT_RECEIVED not in unescape(response.text)


def test_req_fun_017_insert_link_carries_draft_in_text_parameter() -> None:
    world = World()
    _client, support, ticket_id = web_ticket(world)
    page = take_on_page(support, ticket_id)
    href = urlsplit(insert_href(support.client.get(page).text))
    assert href.path == page
    expected = draft_of(world, staff_user(world, SUPPORT), ticket_id)
    assert parse_qs(href.query)["text"] == [expected]


def test_req_fun_017_insert_link_without_javascript_fills_message_field() -> None:
    world = World()
    _client, support, ticket_id = web_ticket(world)
    page = take_on_page(support, ticket_id)
    href = urlsplit(insert_href(support.client.get(page).text))
    response = support.client.get(f"{href.path}?{href.query}")
    assert response.status_code == 200
    expected = draft_of(world, staff_user(world, SUPPORT), ticket_id)
    filled = textarea_text(response.text)
    assert filled
    assert filled == expected[:PREFILL_LIMIT]
    assert filled.startswith("Здравствуйте, Анна Сергеевна!")


def test_req_fun_017_draft_is_not_put_into_message_field_by_itself() -> None:
    world = World()
    _client, support, ticket_id = web_ticket(world)
    page = take_on_page(support, ticket_id)
    assert textarea_text(support.client.get(page).text).strip() == ""


def test_req_fun_017_showing_draft_on_page_adds_no_messages_and_no_audit() -> None:
    world = World()
    client, support, ticket_id = web_ticket(world)
    page = take_on_page(support, ticket_id)
    messages = len(world.tables.messages)
    audit = len(world.tables.audit)
    html = support.client.get(page).text
    href = urlsplit(insert_href(html))
    support.client.get(f"{href.path}?{href.query}")
    support.client.get(f"{page}/chat")
    assert len(world.tables.messages) == messages
    assert len(world.tables.audit) == audit
    chat = unescape(client.client.get(f"/support/{ticket_id}/chat").text)
    assert DOCUMENT_RECEIVED not in chat
