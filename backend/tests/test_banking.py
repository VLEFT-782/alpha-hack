from decimal import Decimal
from uuid import UUID

from world import PASSWORD, World

from app.application.accounts import Password, Registered, RegistrationData, register_user
from app.application.applications import ApplicationCreated, SubmissionRequest, submit_application
from app.application.banking import (
    correct_customer_name,
    decide_application,
    send_support_message,
    support_queue,
    update_application_assignment,
    update_support_case,
)
from app.application.results import NoAccess
from app.domain.audit import AuditAction, AuditSubject
from app.domain.banking import (
    ApplicationAssignmentAction,
    DecisionOutcome,
    NameCorrection,
    SupportCaseAction,
    SupportMessageDraft,
)
from app.domain.credit import ApplicationStatus, NeedRequest
from app.domain.dossier import User, UserRole
from app.domain.identity import parse_email, parse_person_name, parse_phone
from app.domain.money import Money, TermMonths


def staff(world: World, email: str, role: UserRole) -> User:
    result = register_user(
        world.rt,
        RegistrationData(
            email=parse_email(email),
            password=Password(value=PASSWORD),
            name=parse_person_name("Тестов", "Сотрудник", ""),
            phone=parse_phone("+79001112233"),
            role=role,
        ),
    )
    assert isinstance(result, Registered)
    return result.user


def application_for(world: World, customer: User) -> UUID:
    company_id = world.onboard(customer)
    result = submit_application(
        world.rt,
        customer,
        SubmissionRequest(
            company_id=company_id,
            product_code="working-capital",
            need=NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24)),
            request_key="banking-test-application",
        ),
    )
    assert isinstance(result, ApplicationCreated)
    return result.application.id


def test_req_fun_020_credit_decision_is_persisted_and_role_checked() -> None:
    world = World()
    customer = world.register()
    application_id = application_for(world, customer)
    officer = staff(world, "credit-test@example.ru", UserRole.CREDIT_OFFICER)
    other_officer = staff(world, "credit-other-test@example.ru", UserRole.CREDIT_OFFICER)

    assert isinstance(
        decide_application(
            world.rt, customer, application_id, DecisionOutcome.APPROVED, "Проверка пройдена"
        ),
        NoAccess,
    )
    assignment = update_application_assignment(
        world.rt, officer, application_id, ApplicationAssignmentAction.TAKE
    )
    assert not isinstance(assignment, NoAccess)
    assert assignment.assigned_to == officer.id
    assert isinstance(
        update_application_assignment(
            world.rt, other_officer, application_id, ApplicationAssignmentAction.TAKE
        ),
        NoAccess,
    )
    result = decide_application(
        world.rt, officer, application_id, DecisionOutcome.APPROVED, "Проверка пройдена"
    )

    assert not isinstance(result, NoAccess)
    assert result.outcome is DecisionOutcome.APPROVED
    assert world.tables.applications[0].status is ApplicationStatus.APPROVED
    assert world.tables.decisions == [result]
    assert [event.action for event in world.tables.audit_events] == [
        AuditAction.SUBMITTED,
        AuditAction.ASSIGNED,
        AuditAction.APPROVED,
    ]
    assert all(event.subject is AuditSubject.APPLICATION for event in world.tables.audit_events)


def _assert_support_case_audit(world: World) -> None:
    assert [event.action for event in world.tables.audit_events] == [
        AuditAction.SUBMITTED,
        AuditAction.ASSIGNED,
        AuditAction.CLOSED,
        AuditAction.REOPENED,
    ]
    assert all(event.subject is AuditSubject.SUPPORT_CASE for event in world.tables.audit_events)


def test_support_chat_assign_reply_close_and_reopen() -> None:
    world = World()
    customer = world.register()
    agent = staff(world, "support-test@example.ru", UserRole.SUPPORT_AGENT)
    other_agent = staff(world, "support-other@example.ru", UserRole.SUPPORT_AGENT)

    sent = send_support_message(world.rt, customer, SupportMessageDraft(body="Нужна помощь"))
    assert not isinstance(sent, NoAccess)
    assert sent.case is not None
    case_id = sent.case.id
    assert sent.messages[0].body == "Нужна помощь"
    queue = support_queue(world.rt, agent)
    assert not isinstance(queue, NoAccess)
    assert len(queue) == 1
    assigned = update_support_case(world.rt, agent, case_id, SupportCaseAction.TAKE)
    assert not isinstance(assigned, NoAccess)
    assert assigned.assigned_to == agent.id
    assert isinstance(
        send_support_message(
            world.rt, other_agent, SupportMessageDraft(body="Чужой ответ"), case_id
        ),
        NoAccess,
    )

    reply = send_support_message(world.rt, agent, SupportMessageDraft(body="Уже помогаю"), case_id)
    assert not isinstance(reply, NoAccess)
    assert reply.case is not None
    assert [message.body for message in reply.messages] == ["Нужна помощь", "Уже помогаю"]
    original_created_at = reply.case.created_at
    closed = update_support_case(world.rt, agent, case_id, SupportCaseAction.CLOSE)
    assert not isinstance(closed, NoAccess)
    reopened = send_support_message(world.rt, customer, SupportMessageDraft(body="Есть ещё вопрос"))

    assert not isinstance(reopened, NoAccess)
    assert reopened.case is not None
    assert reopened.case.created_at == original_created_at
    assert reopened.case.assigned_to is None
    assert [message.body for message in reopened.messages] == [
        "Нужна помощь",
        "Уже помогаю",
        "Есть ещё вопрос",
    ]
    _assert_support_case_audit(world)


def test_support_case_return_is_audited() -> None:
    world = World()
    customer = world.register()
    agent = staff(world, "support-return-test@example.ru", UserRole.SUPPORT_AGENT)
    sent = send_support_message(world.rt, customer, SupportMessageDraft(body="Обращение"))
    assert not isinstance(sent, NoAccess)
    assert sent.case is not None
    assigned = update_support_case(world.rt, agent, sent.case.id, SupportCaseAction.TAKE)
    assert not isinstance(assigned, NoAccess)
    returned = update_support_case(world.rt, agent, sent.case.id, SupportCaseAction.RETURN)

    assert not isinstance(returned, NoAccess)
    assert returned.assigned_to is None
    assert [event.action for event in world.tables.audit_events] == [
        AuditAction.SUBMITTED,
        AuditAction.ASSIGNED,
        AuditAction.RETURNED,
    ]


def test_support_name_correction_requires_customer_attachment_and_audits_change() -> None:
    world = World()
    customer = world.register()
    agent = staff(world, "support-name-test@example.ru", UserRole.SUPPORT_AGENT)
    message = send_support_message(
        world.rt,
        customer,
        SupportMessageDraft(
            body="Документ во вложении",
            file_name="document.pdf",
            media_type="application/pdf",
            file_content=b"%PDF-synthetic-document",
        ),
    )
    assert not isinstance(message, NoAccess)
    assert message.case is not None
    case_id = message.case.id
    assigned = update_support_case(world.rt, agent, case_id, SupportCaseAction.TAKE)
    assert not isinstance(assigned, NoAccess)
    corrected = correct_customer_name(
        world.rt,
        agent,
        case_id,
        NameCorrection(
            last_name="Петрова",
            first_name="Мария",
            patronymic="Ивановна",
            reason="Исправлено по документу",
        ),
    )

    assert not isinstance(corrected, NoAccess)
    assert corrected.customer_name == "Петрова Мария Ивановна"
    assert world.tables.users[0].name.full == corrected.customer_name
    assert len(world.tables.name_changes) == 1
    assert world.tables.name_changes[0].previous_name == customer.name.full
    assert world.tables.audit_events[-1].action is AuditAction.NAME_CORRECTED
    assert world.tables.audit_events[-1].reason == "Исправлено по документу"
