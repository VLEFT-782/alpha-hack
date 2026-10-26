from types import MappingProxyType
from uuid import UUID

from app.application.common import find_active_membership
from app.application.dossier import load_dossier
from app.application.results import NoAccess
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.credit import Application
from app.domain.dossier import Company, MembershipRole, User
from app.domain.facts import FactCode
from app.logic.readiness import BlockerKind, Readiness

WAITING_LABELS = MappingProxyType(
    {
        BlockerKind.REGISTRY_UNAVAILABLE: "Ждём ответ реестра",
        BlockerKind.BUREAU_UNAVAILABLE: "Ждём бюро кредитных историй",
        BlockerKind.REPRESENTATIVE_MISMATCH: "Ждёт исправления ФИО в поддержке",
    }
)


def waiting_reason(readiness: Readiness) -> str | None:
    """Клиент ничего сделать не может и ждёт внешний источник или поддержку: говорим об этом."""
    kinds = [blocker.kind for blocker in readiness.blockers]
    if readiness.stop is not None or not kinds or any(kind not in WAITING_LABELS for kind in kinds):
        return None
    return WAITING_LABELS[kinds[0]]


@value_object
class CompanySummary:
    company: Company
    title: str
    can_submit: bool
    blockers_count: int
    stop: str | None
    waiting: str | None = None


@value_object
class ApplicationCard:
    application: Application
    company: Company
    title: str
    is_owner: bool


def list_companies(rt: Runtime, user: User) -> tuple[CompanySummary, ...]:
    with rt.storage.transaction() as repos:
        memberships = repos.companies.list_memberships(user.id)
    summaries = []
    for membership in memberships:
        dossier = load_dossier(rt, user, membership.company_id)
        if isinstance(dossier, NoAccess):
            continue
        name = dossier.snapshot.find_text(FactCode.LEGAL_NAME)
        summaries.append(
            CompanySummary(
                company=dossier.company,
                title=name or f"Компания, ИНН {dossier.company.inn.value}",
                can_submit=dossier.readiness.can_submit,
                blockers_count=len(dossier.readiness.blockers),
                stop=dossier.readiness.stop.message if dossier.readiness.stop else None,
                waiting=waiting_reason(dossier.readiness),
            )
        )
    return tuple(summaries)


def get_application(rt: Runtime, user: User, application_id: UUID) -> ApplicationCard | NoAccess:
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None:
            return NoAccess()
        membership = find_active_membership(repos, user.id, application.company_id)
        if membership is None:
            return NoAccess()
        company = repos.companies.find_by_id(application.company_id)
    if company is None:
        return NoAccess()
    name = next(
        (e.value for e in application.snapshot if e.code is FactCode.LEGAL_NAME),
        f"Компания, ИНН {company.inn.value}",
    )
    return ApplicationCard(
        application=application,
        company=company,
        title=str(name),
        is_owner=membership.role is MembershipRole.OWNER,
    )


@value_object
class ApplicationSummary:
    application: Application
    title: str


def list_applications(rt: Runtime, user: User) -> tuple[ApplicationSummary, ...]:
    """Заявки по всем компаниям пользователя, сначала новые."""
    with rt.storage.transaction() as repos:
        memberships = [m for m in repos.companies.list_memberships(user.id) if m.is_active]
        found = [
            application
            for membership in memberships
            for application in repos.applications.list_for_company(membership.company_id)
        ]
    found.sort(key=lambda application: application.created_at, reverse=True)
    return tuple(
        ApplicationSummary(application=application, title=_snapshot_title(application))
        for application in found
    )


def _snapshot_title(application: Application) -> str:
    name = next((e.value for e in application.snapshot if e.code is FactCode.LEGAL_NAME), None)
    return str(name) if name is not None else "Компания"
