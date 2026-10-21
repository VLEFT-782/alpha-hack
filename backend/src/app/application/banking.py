from uuid import UUID

from app.application.queries import ApplicationCard
from app.application.results import NoAccess
from app.application.runtime import Runtime
from app.domain.audit import AuditAction, AuditEvent, AuditSubject
from app.domain.banking import (
    ApplicationAssignmentAction,
    ApplicationDecision,
    DecisionOutcome,
    NameChangeAudit,
    NameCorrection,
    SupportCase,
    SupportCaseAction,
    SupportCaseStatus,
    SupportMessage,
    SupportMessageDraft,
)
from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import User, UserRole
from app.domain.facts import FactCode
from app.domain.identity import parse_person_name
from app.ports.repositories import Repositories


@value_object
class BankingApplication:
    card: ApplicationCard
    customer_email: str
    audit_events: tuple[AuditEvent, ...] = ()


@value_object
class SupportConversation:
    case: SupportCase | None
    customer_name: str
    customer_email: str
    messages: tuple[SupportMessage, ...]
    audit_events: tuple[AuditEvent, ...] = ()


@value_object
class SupportQueueEntry:
    case: SupportCase
    customer_name: str
    customer_email: str
    last_message: SupportMessage | None


def _name_for_application(application: Application, fallback: str) -> str:
    name = next(
        (entry.value for entry in application.snapshot if entry.code is FactCode.LEGAL_NAME),
        fallback,
    )
    return str(name)


def _user_id_value(user_id: UUID | None) -> str | None:
    return str(user_id) if user_id is not None else None


def list_credit_queue(rt: Runtime, user: User) -> tuple[BankingApplication, ...] | NoAccess:
    if user.role is not UserRole.CREDIT_OFFICER:
        return NoAccess()
    with rt.storage.transaction() as repos:
        result = []
        for application in repos.applications.list_all():
            if application.status is not ApplicationStatus.IN_PROCESSING:
                continue
            if application.assigned_to is not None and application.assigned_to != user.id:
                continue
            company = repos.companies.find_by_id(application.company_id)
            customer = repos.users.find_by_id(application.created_by)
            if company is None or customer is None:
                continue
            title = _name_for_application(application, f"Компания, ИНН {company.inn.value}")
            result.append(
                BankingApplication(
                    card=ApplicationCard(application=application, company=company, title=title),
                    customer_email=customer.email.value,
                )
            )
    return tuple(result)


def get_banking_application(
    rt: Runtime, user: User, application_id: UUID
) -> tuple[BankingApplication, tuple[ApplicationDecision, ...]] | NoAccess:
    if user.role is not UserRole.CREDIT_OFFICER:
        return NoAccess()
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None or application.assigned_to not in {None, user.id}:
            return NoAccess()
        company = repos.companies.find_by_id(application.company_id)
        customer = repos.users.find_by_id(application.created_by)
        decisions = repos.applications.decisions_for(application.id)
        audit_events = repos.audit_events.list_for(AuditSubject.APPLICATION, application.id)
    if company is None or customer is None:
        return NoAccess()
    card = ApplicationCard(
        application=application,
        company=company,
        title=_name_for_application(application, f"Компания, ИНН {company.inn.value}"),
    )
    return (
        BankingApplication(
            card=card,
            customer_email=customer.email.value,
            audit_events=audit_events,
        ),
        decisions,
    )


def decide_application(
    rt: Runtime, user: User, application_id: UUID, outcome: DecisionOutcome, reason: str
) -> ApplicationDecision | NoAccess:
    if user.role is not UserRole.CREDIT_OFFICER or not reason.strip():
        return NoAccess()
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if (
            application is None
            or application.status is not ApplicationStatus.IN_PROCESSING
            or application.assigned_to != user.id
        ):
            return NoAccess()
        decision = ApplicationDecision(
            id=rt.ids.new_id(),
            application_id=application_id,
            actor_id=user.id,
            outcome=outcome,
            reason=reason.strip(),
            created_at=rt.clock.now(),
        )
        if not repos.applications.save_decision(decision):
            return NoAccess()
        repos.audit_events.add(
            AuditEvent(
                id=rt.ids.new_id(),
                subject=AuditSubject.APPLICATION,
                subject_id=application_id,
                actor_id=user.id,
                action=(
                    AuditAction.APPROVED
                    if outcome is DecisionOutcome.APPROVED
                    else AuditAction.REJECTED
                ),
                previous_value=application.status.value,
                current_value=(
                    ApplicationStatus.APPROVED.value
                    if outcome is DecisionOutcome.APPROVED
                    else ApplicationStatus.REJECTED.value
                ),
                reason=reason.strip(),
                created_at=decision.created_at,
            )
        )
    return decision


def update_application_assignment(
    rt: Runtime, user: User, application_id: UUID, action: ApplicationAssignmentAction
) -> Application | NoAccess:
    if user.role is not UserRole.CREDIT_OFFICER:
        return NoAccess()
    with rt.storage.transaction() as repos:
        previous = repos.applications.find_by_id(application_id)
        application = (
            repos.applications.assign_to(application_id, user.id)
            if action is ApplicationAssignmentAction.TAKE
            else repos.applications.release_by(application_id, user.id)
        )
        if application is not None and previous is not None:
            repos.audit_events.add(
                AuditEvent(
                    id=rt.ids.new_id(),
                    subject=AuditSubject.APPLICATION,
                    subject_id=application_id,
                    actor_id=user.id,
                    action=(
                        AuditAction.ASSIGNED
                        if action is ApplicationAssignmentAction.TAKE
                        else AuditAction.RETURNED
                    ),
                    previous_value=_user_id_value(previous.assigned_to),
                    current_value=_user_id_value(application.assigned_to),
                    reason=None,
                    created_at=rt.clock.now(),
                )
            )
    return application if application is not None else NoAccess()


def _conversation(
    repos: Repositories, case: SupportCase, *, include_audit: bool = False
) -> SupportConversation | NoAccess:
    customer = repos.users.find_by_id(case.user_id)
    if customer is None:
        return NoAccess()
    return SupportConversation(
        case=case,
        customer_name=customer.name.full,
        customer_email=customer.email.value,
        messages=repos.support_messages.list_for_case(case.id),
        audit_events=(
            repos.audit_events.list_for(AuditSubject.SUPPORT_CASE, case.id) if include_audit else ()
        ),
    )


def customer_conversation(rt: Runtime, user: User) -> SupportConversation | NoAccess:
    if user.role is not UserRole.CLIENT:
        return NoAccess()
    with rt.storage.transaction() as repos:
        case = repos.support_cases.find_for_user(user.id)
        customer = repos.users.find_by_id(user.id)
        if customer is None:
            return NoAccess()
        if case is None:
            return SupportConversation(
                case=None,
                customer_name=customer.name.full,
                customer_email=customer.email.value,
                messages=(),
                audit_events=(),
            )
        return _conversation(repos, case, include_audit=user.role is UserRole.SUPPORT_AGENT)


def support_queue(rt: Runtime, user: User) -> tuple[SupportQueueEntry, ...] | NoAccess:
    if user.role is not UserRole.SUPPORT_AGENT:
        return NoAccess()
    with rt.storage.transaction() as repos:
        entries = []
        for case in repos.support_cases.list_queue(assigned_to=user.id):
            customer = repos.users.find_by_id(case.user_id)
            if customer is None:
                continue
            messages = repos.support_messages.list_for_case(case.id)
            entries.append(
                SupportQueueEntry(
                    case=case,
                    customer_name=customer.name.full,
                    customer_email=customer.email.value,
                    last_message=messages[-1] if messages else None,
                )
            )
    return tuple(entries)


def support_conversation(rt: Runtime, user: User, case_id: UUID) -> SupportConversation | NoAccess:
    if user.role not in {UserRole.CLIENT, UserRole.SUPPORT_AGENT}:
        return NoAccess()
    with rt.storage.transaction() as repos:
        case = repos.support_cases.find_by_id(case_id)
        if case is None or (user.role is UserRole.CLIENT and case.user_id != user.id):
            return NoAccess()
        if user.role is UserRole.SUPPORT_AGENT and case.assigned_to not in {None, user.id}:
            return NoAccess()
        return _conversation(repos, case, include_audit=user.role is UserRole.SUPPORT_AGENT)


def send_support_message(
    rt: Runtime,
    user: User,
    draft: SupportMessageDraft,
    case_id: UUID | None = None,
) -> SupportConversation | NoAccess:
    if user.role not in {UserRole.CLIENT, UserRole.SUPPORT_AGENT}:
        return NoAccess()
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        existing_case = None
        if user.role is UserRole.CLIENT:
            existing_case = repos.support_cases.find_for_user(user.id)
        if user.role is UserRole.CLIENT:
            case = repos.support_cases.open_for_user(user.id, now, rt.ids.new_id())
            if existing_case is None or existing_case.status is SupportCaseStatus.CLOSED:
                opening_action = (
                    AuditAction.SUBMITTED if existing_case is None else AuditAction.REOPENED
                )
                repos.audit_events.add(
                    AuditEvent(
                        id=rt.ids.new_id(),
                        subject=AuditSubject.SUPPORT_CASE,
                        subject_id=case.id,
                        actor_id=user.id,
                        action=opening_action,
                        previous_value=(
                            None if existing_case is None else existing_case.status.value
                        ),
                        current_value=case.status.value,
                        reason=None,
                        created_at=now,
                    )
                )
        else:
            existing_case = repos.support_cases.find_by_id(case_id) if case_id else None
            if existing_case is None or existing_case.assigned_to not in {None, user.id}:
                return NoAccess()
            case = SupportCase(
                id=existing_case.id,
                user_id=existing_case.user_id,
                created_at=existing_case.created_at,
                updated_at=now,
                status=SupportCaseStatus.OPEN,
                assigned_to=user.id,
            )
            repos.support_cases.save(case)
        repos.support_messages.add(
            SupportMessage(
                id=rt.ids.new_id(),
                case_id=case.id,
                author_id=user.id,
                body=draft.body.strip(),
                created_at=now,
                file_name=draft.file_name,
                media_type=draft.media_type,
                file_content=draft.file_content,
            )
        )
        case = SupportCase(
            id=case.id,
            user_id=case.user_id,
            created_at=case.created_at,
            updated_at=now,
            status=SupportCaseStatus.OPEN,
            assigned_to=case.assigned_to,
        )
        repos.support_cases.save(case)
        return _conversation(repos, case, include_audit=user.role is UserRole.SUPPORT_AGENT)


def update_support_case(
    rt: Runtime, user: User, case_id: UUID, action: SupportCaseAction
) -> SupportCase | NoAccess:
    if user.role is not UserRole.SUPPORT_AGENT:
        return NoAccess()
    with rt.storage.transaction() as repos:
        case = repos.support_cases.find_by_id(case_id)
        if case is None or not _can_update_case(case, user, action):
            return NoAccess()
        updated = SupportCase(
            id=case.id,
            user_id=case.user_id,
            created_at=case.created_at,
            updated_at=rt.clock.now(),
            status=(
                SupportCaseStatus.CLOSED
                if action is SupportCaseAction.CLOSE
                else SupportCaseStatus.OPEN
            ),
            assigned_to=user.id if action is SupportCaseAction.TAKE else None,
        )
        repos.support_cases.save(updated)
        action_value = (
            AuditAction.ASSIGNED
            if action is SupportCaseAction.TAKE
            else AuditAction.CLOSED
            if action is SupportCaseAction.CLOSE
            else AuditAction.RETURNED
        )
        repos.audit_events.add(
            AuditEvent(
                id=rt.ids.new_id(),
                subject=AuditSubject.SUPPORT_CASE,
                subject_id=case_id,
                actor_id=user.id,
                action=action_value,
                previous_value=(
                    case.status.value
                    if action is SupportCaseAction.CLOSE
                    else _user_id_value(case.assigned_to)
                ),
                current_value=(
                    updated.status.value
                    if action is SupportCaseAction.CLOSE
                    else _user_id_value(updated.assigned_to)
                ),
                reason=None,
                created_at=updated.updated_at,
            )
        )
    return updated


def _can_update_case(case: SupportCase, user: User, action: SupportCaseAction) -> bool:
    if case.status is SupportCaseStatus.CLOSED:
        return False
    if action is SupportCaseAction.TAKE:
        return case.assigned_to in {None, user.id}
    return case.assigned_to == user.id


def get_attachment(rt: Runtime, user: User, message_id: UUID) -> SupportMessage | NoAccess:
    if user.role not in {UserRole.CLIENT, UserRole.SUPPORT_AGENT}:
        return NoAccess()
    with rt.storage.transaction() as repos:
        message = repos.support_messages.find_by_id(message_id)
        if message is None:
            return NoAccess()
        case = repos.support_cases.find_by_id(message.case_id)
        if case is None or not _can_read_case(case, user):
            return NoAccess()
    return message


def _can_read_case(case: SupportCase, user: User) -> bool:
    if user.role is UserRole.CLIENT:
        return case.user_id == user.id
    return case.assigned_to in {None, user.id}


def correct_customer_name(
    rt: Runtime,
    user: User,
    case_id: UUID,
    correction: NameCorrection,
) -> SupportConversation | NoAccess:
    if user.role is not UserRole.SUPPORT_AGENT:
        return NoAccess()
    new_name = parse_person_name(correction.last_name, correction.first_name, correction.patronymic)
    with rt.storage.transaction() as repos:
        case = repos.support_cases.find_by_id(case_id)
        customer = repos.users.find_by_id(case.user_id) if case is not None else None
        if case is None or customer is None or not _can_change_name(case, user, repos):
            return NoAccess()
        repos.users.update_name(customer.id, new_name)
        repos.name_changes.add(
            NameChangeAudit(
                id=rt.ids.new_id(),
                actor_id=user.id,
                user_id=customer.id,
                previous_name=customer.name.full,
                new_name=new_name.full,
                reason=correction.reason.strip(),
                created_at=rt.clock.now(),
            )
        )
        repos.audit_events.add(
            AuditEvent(
                id=rt.ids.new_id(),
                subject=AuditSubject.SUPPORT_CASE,
                subject_id=case_id,
                actor_id=user.id,
                action=AuditAction.NAME_CORRECTED,
                previous_value=customer.name.full,
                current_value=new_name.full,
                reason=correction.reason.strip(),
                created_at=rt.clock.now(),
            )
        )
        return _conversation(repos, case)


def _can_change_name(case: SupportCase, user: User, repos: Repositories) -> bool:
    if case.status is SupportCaseStatus.CLOSED or case.assigned_to != user.id:
        return False
    messages = repos.support_messages.list_for_case(case.id)
    return any(m.author_id == case.user_id and m.file_content is not None for m in messages)
