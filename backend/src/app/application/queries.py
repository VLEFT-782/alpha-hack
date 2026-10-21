from uuid import UUID

from app.application.common import find_active_membership
from app.application.dossier import load_dossier
from app.application.results import NoAccess
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.credit import Application
from app.domain.dossier import Company, User
from app.domain.facts import FactCode


@value_object
class CompanySummary:
    company: Company
    title: str
    can_submit: bool
    blockers_count: int
    stop: str | None


@value_object
class ApplicationCard:
    application: Application
    company: Company
    title: str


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
            )
        )
    return tuple(summaries)


def get_application(rt: Runtime, user: User, application_id: UUID) -> ApplicationCard | NoAccess:
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None:
            return NoAccess()
        if find_active_membership(repos, user.id, application.company_id) is None:
            return NoAccess()
        company = repos.companies.find_by_id(application.company_id)
    if company is None:
        return NoAccess()
    name = next(
        (e.value for e in application.snapshot if e.code is FactCode.LEGAL_NAME),
        f"Компания, ИНН {company.inn.value}",
    )
    return ApplicationCard(application=application, company=company, title=str(name))


def list_applications(rt: Runtime, user: User) -> tuple[ApplicationCard, ...]:
    with rt.storage.transaction() as repos:
        memberships = repos.companies.list_memberships(user.id)
        company_ids = tuple(m.company_id for m in memberships if m.is_active)
        cards = []
        for company_id in company_ids:
            company = repos.companies.find_by_id(company_id)
            if company is None:
                continue
            for application in repos.applications.list_for_company(company_id):
                name = next(
                    (
                        entry.value
                        for entry in application.snapshot
                        if entry.code is FactCode.LEGAL_NAME
                    ),
                    f"Компания, ИНН {company.inn.value}",
                )
                cards.append(
                    ApplicationCard(application=application, company=company, title=str(name))
                )
    return tuple(sorted(cards, key=lambda card: card.application.created_at, reverse=True))
