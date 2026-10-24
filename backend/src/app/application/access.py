"""Доступ к компании: запрос доступа и приглашение (docs/architecture/client-data-flow.md).

Пользователь и компания связаны участием. Владелец (тот, кто первым подтвердил ИНН) одобряет
запросы и приглашает других; участник видит досье и заявки, но подаёт заявку только владелец.
"""

from uuid import UUID

from app.application.audit import AuditDraft, actor_of, write_audit
from app.application.common import find_active_membership
from app.application.results import NoAccess, Refused, Saved
from app.application.runtime import Runtime
from app.domain.audit import AuditAction
from app.domain.base import value_object
from app.domain.dossier import (
    Company,
    Membership,
    MembershipRole,
    MembershipStatus,
    User,
)
from app.domain.facts import FactCode
from app.domain.identity import Email, Inn
from app.logic.snapshot import build_snapshot
from app.ports.repositories import Repositories

REOPENABLE = frozenset(
    {MembershipStatus.DECLINED, MembershipStatus.REVOKED, MembershipStatus.REMOVED}
)
INVITE_SENT = "Если пользователь с этим адресом зарегистрирован, он увидит приглашение в кабинете."


@value_object
class MemberLine:
    membership: Membership
    name: str
    email: str


@value_object
class Invitation:
    membership: Membership
    company: Company
    title: str


def _title(repos: Repositories, company: Company, rt: Runtime) -> str:
    snapshot = build_snapshot(repos.facts.list_for_company(company.id), rt.clock.now())
    return snapshot.find_text(FactCode.LEGAL_NAME) or f"Компания, ИНН {company.inn.value}"


def _pending(rt: Runtime, user: User, company: Company, status: MembershipStatus) -> Membership:
    return Membership(
        user_id=user.id,
        company_id=company.id,
        role=MembershipRole.MEMBER,
        status=status,
        created_at=rt.clock.now(),
    )


def request_access(rt: Runtime, user: User, inn: Inn) -> Saved | Refused | NoAccess:
    """Запрос доступа к компании, которую уже завёл другой пользователь."""
    with rt.storage.transaction() as repos:
        company = repos.companies.find_by_inn(inn)
        if company is None or user.is_staff:
            return NoAccess()
        existing = repos.companies.find_membership(user.id, company.id)
        if existing is not None and existing.status not in REOPENABLE:
            return Refused(reason="Запрос уже отправлен или доступ уже есть")
        repos.companies.save_membership(_pending(rt, user, company, MembershipStatus.REQUESTED))
        draft = AuditDraft(
            action=AuditAction.ACCESS_REQUESTED,
            summary=f"Запрошен доступ к компании ИНН {inn.value}",
            company_id=company.id,
            subject_user_id=user.id,
        )
        write_audit(repos, rt.ids, rt.clock.now(), actor_of(user), draft)
    return Saved()


def _owner_of(repos: Repositories, user: User, company_id: UUID) -> bool:
    membership = find_active_membership(repos, user.id, company_id)
    return membership is not None and membership.role is MembershipRole.OWNER


def _member_line(repos: Repositories, membership: Membership) -> MemberLine | None:
    member = repos.users.find_by_id(membership.user_id)
    if member is None:
        return None
    return MemberLine(membership=membership, name=member.name.full, email=member.email.value)


def list_members(rt: Runtime, owner: User, company_id: UUID) -> tuple[MemberLine, ...] | NoAccess:
    with rt.storage.transaction() as repos:
        if not _owner_of(repos, owner, company_id):
            return NoAccess()
        lines = (_member_line(repos, m) for m in repos.companies.list_members(company_id))
        return tuple(line for line in lines if line is not None)


@value_object
class Answer:
    """Решение по участию: кто решает, о ком, в каком статусе ждать и во что перевести."""

    company_id: UUID
    member_id: UUID
    expected: MembershipStatus
    target: MembershipStatus
    action: AuditAction
    summary: str
    needs_owner: bool


def _answer(rt: Runtime, actor: User, answer: Answer) -> Saved | Refused | NoAccess:
    """Проверка прав и изменение участия в одной транзакции: между ними ничего не вклинится."""
    with rt.storage.transaction() as repos:
        if answer.needs_owner and not _owner_of(repos, actor, answer.company_id):
            return NoAccess()
        membership = repos.companies.find_membership(answer.member_id, answer.company_id)
        if membership is None or membership.status is not answer.expected:
            return Refused(reason="Запрос уже обработан")
        repos.companies.save_membership(
            Membership(
                user_id=membership.user_id,
                company_id=membership.company_id,
                role=membership.role,
                status=answer.target,
                created_at=membership.created_at,
            )
        )
        draft = AuditDraft(
            action=answer.action,
            summary=answer.summary,
            company_id=answer.company_id,
            subject_user_id=answer.member_id,
        )
        write_audit(repos, rt.ids, rt.clock.now(), actor_of(actor), draft)
    return Saved()


@value_object
class Member:
    """О ком решение владельца: компания и пользователь, запросивший доступ."""

    company_id: UUID
    user_id: UUID


def grant_access(rt: Runtime, owner: User, member: Member) -> Saved | Refused | NoAccess:
    answer = Answer(
        company_id=member.company_id,
        member_id=member.user_id,
        expected=MembershipStatus.REQUESTED,
        target=MembershipStatus.ACTIVE,
        action=AuditAction.ACCESS_GRANTED,
        summary="Владелец открыл доступ к компании",
        needs_owner=True,
    )
    return _answer(rt, owner, answer)


def decline_access(rt: Runtime, owner: User, member: Member) -> Saved | Refused | NoAccess:
    answer = Answer(
        company_id=member.company_id,
        member_id=member.user_id,
        expected=MembershipStatus.REQUESTED,
        target=MembershipStatus.DECLINED,
        action=AuditAction.ACCESS_DECLINED,
        summary="Владелец отклонил запрос доступа",
        needs_owner=True,
    )
    return _answer(rt, owner, answer)


def invite_member(rt: Runtime, owner: User, company_id: UUID, email: Email) -> Saved | NoAccess:
    """Приглашение по адресу. Ответ одинаков, есть такой пользователь или нет."""
    with rt.storage.transaction() as repos:
        company = repos.companies.find_by_id(company_id)
        if company is None or not _owner_of(repos, owner, company_id):
            return NoAccess()
        invitee = repos.users.find_by_email(email)
        if invitee is None or invitee.is_staff or invitee.id == owner.id:
            return Saved()
        existing = repos.companies.find_membership(invitee.id, company_id)
        if existing is not None and existing.status not in REOPENABLE:
            return Saved()
        repos.companies.save_membership(_pending(rt, invitee, company, MembershipStatus.INVITED))
        draft = AuditDraft(
            action=AuditAction.MEMBER_INVITED,
            summary="Владелец пригласил пользователя в компанию",
            company_id=company_id,
            subject_user_id=invitee.id,
        )
        write_audit(repos, rt.ids, rt.clock.now(), actor_of(owner), draft)
    return Saved()


def _invitation(repos: Repositories, rt: Runtime, membership: Membership) -> Invitation | None:
    company = repos.companies.find_by_id(membership.company_id)
    if membership.status is not MembershipStatus.INVITED or company is None:
        return None
    return Invitation(membership=membership, company=company, title=_title(repos, company, rt))


def list_invitations(rt: Runtime, user: User) -> tuple[Invitation, ...]:
    with rt.storage.transaction() as repos:
        found = (_invitation(repos, rt, m) for m in repos.companies.list_memberships(user.id))
        return tuple(invitation for invitation in found if invitation is not None)


def list_pending_requests(rt: Runtime, user: User) -> tuple[Invitation, ...]:
    """Запросы доступа, которые пользователь отправил и на которые владелец ещё не ответил."""
    with rt.storage.transaction() as repos:
        found = []
        for membership in repos.companies.list_memberships(user.id):
            company = repos.companies.find_by_id(membership.company_id)
            if membership.status is MembershipStatus.REQUESTED and company is not None:
                found.append(
                    Invitation(
                        membership=membership,
                        company=company,
                        title=f"Компания, ИНН {company.inn.value}",
                    )
                )
        return tuple(found)


def accept_invitation(rt: Runtime, user: User, company_id: UUID) -> Saved | Refused | NoAccess:
    answer = Answer(
        company_id=company_id,
        member_id=user.id,
        expected=MembershipStatus.INVITED,
        target=MembershipStatus.ACTIVE,
        action=AuditAction.INVITATION_ACCEPTED,
        summary="Пользователь принял приглашение",
        needs_owner=False,
    )
    return _answer(rt, user, answer)


def decline_invitation(rt: Runtime, user: User, company_id: UUID) -> Saved | Refused | NoAccess:
    answer = Answer(
        company_id=company_id,
        member_id=user.id,
        expected=MembershipStatus.INVITED,
        target=MembershipStatus.DECLINED,
        action=AuditAction.INVITATION_DECLINED,
        summary="Пользователь отклонил приглашение",
        needs_owner=False,
    )
    return _answer(rt, user, answer)


def has_pending_request(rt: Runtime, user: User, inn: Inn) -> bool:
    """Отправлен ли уже запрос доступа к компании с этим ИНН."""
    with rt.storage.transaction() as repos:
        company = repos.companies.find_by_inn(inn)
        if company is None:
            return False
        membership = repos.companies.find_membership(user.id, company.id)
    return membership is not None and membership.status is MembershipStatus.REQUESTED
