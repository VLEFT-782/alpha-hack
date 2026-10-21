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


def list_members(rt: Runtime, owner: User, company_id: UUID) -> tuple[MemberLine, ...] | NoAccess:
    with rt.storage.transaction() as repos:
        if not _owner_of(repos, owner, company_id):
            return NoAccess()
        lines = []
        for membership in repos.companies.list_members(company_id):
            member = repos.users.find_by_id(membership.user_id)
            if member is not None:
                lines.append(
                    MemberLine(
                        membership=membership, name=member.name.full, email=member.email.value
                    )
                )
    return tuple(lines)


@value_object
class Answer:
    """Решение по участию: кто решает, о ком, в каком статусе ждать и во что перевести."""

    company_id: UUID
    member_id: UUID
    expected: MembershipStatus
    target: MembershipStatus
    action: AuditAction
    summary: str


def _answer(rt: Runtime, actor: User, answer: Answer) -> Saved | Refused:
    with rt.storage.transaction() as repos:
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


def answer_request(
    rt: Runtime, owner: User, company_id: UUID, member_id: UUID, *, grant: bool
) -> Saved | Refused | NoAccess:
    with rt.storage.transaction() as repos:
        if not _owner_of(repos, owner, company_id):
            return NoAccess()
    answer = Answer(
        company_id=company_id,
        member_id=member_id,
        expected=MembershipStatus.REQUESTED,
        target=MembershipStatus.ACTIVE if grant else MembershipStatus.DECLINED,
        action=AuditAction.ACCESS_GRANTED if grant else AuditAction.ACCESS_DECLINED,
        summary="Владелец открыл доступ к компании"
        if grant
        else "Владелец отклонил запрос доступа",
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


def list_invitations(rt: Runtime, user: User) -> tuple[Invitation, ...]:
    with rt.storage.transaction() as repos:
        invitations = []
        for membership in repos.companies.list_memberships(user.id):
            company = repos.companies.find_by_id(membership.company_id)
            if membership.status is MembershipStatus.INVITED and company is not None:
                invitations.append(
                    Invitation(
                        membership=membership, company=company, title=_title(repos, company, rt)
                    )
                )
    return tuple(invitations)


def answer_invitation(
    rt: Runtime, user: User, company_id: UUID, *, accept: bool
) -> Saved | Refused:
    answer = Answer(
        company_id=company_id,
        member_id=user.id,
        expected=MembershipStatus.INVITED,
        target=MembershipStatus.ACTIVE if accept else MembershipStatus.DECLINED,
        action=AuditAction.INVITATION_ACCEPTED if accept else AuditAction.INVITATION_DECLINED,
        summary="Пользователь принял приглашение"
        if accept
        else "Пользователь отклонил приглашение",
    )
    return _answer(rt, user, answer)


def find_pending_request(rt: Runtime, user: User, inn: Inn) -> bool:
    """Отправлен ли уже запрос доступа к компании с этим ИНН."""
    with rt.storage.transaction() as repos:
        company = repos.companies.find_by_inn(inn)
        if company is None:
            return False
        membership = repos.companies.find_membership(user.id, company.id)
    return membership is not None and membership.status is MembershipStatus.REQUESTED
