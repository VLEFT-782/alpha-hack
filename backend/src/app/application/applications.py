from uuid import UUID

from app.application.audit import AuditDraft, actor_of, write_audit
from app.application.dossier import Dossier, load_dossier
from app.application.offers import OffersUnavailable, calculate_offers
from app.application.results import NoAccess
from app.application.runtime import Runtime
from app.domain.audit import AuditAction
from app.domain.base import value_object
from app.domain.credit import (
    Application,
    ApplicationStatus,
    NeedRequest,
    RiskScore,
    SnapshotEntry,
    Suitable,
    Unsuitable,
)
from app.domain.dossier import MembershipRole, User
from app.logic.formatting import format_money
from app.ports.repositories import DuplicateError

NOT_ALLOWED_NOW = "Подать заявку сейчас нельзя"
OPEN_PRODUCT = "По этому продукту уже есть заявка в работе: дождитесь решения или отзовите её"


@value_object
class SubmissionRequest:
    company_id: UUID
    product_code: str
    need: NeedRequest
    request_key: str


@value_object
class ApplicationCreated:
    application: Application


@value_object
class ApplicationExists:
    """Повторная отправка того же запроса: возвращается уже созданная заявка."""

    application: Application


@value_object
class SubmissionRefused:
    reasons: tuple[str, ...]


@value_object
class Approved:
    """Заявку можно создавать: продукт подходит на текущем снимке фактов."""

    verdict: Suitable
    risk: RiskScore


type SubmissionResult = ApplicationCreated | ApplicationExists | SubmissionRefused | NoAccess


def _eligibility(dossier: Dossier, product_code: str) -> SubmissionRefused | None:
    if product_code in dossier.open_product_codes:
        return SubmissionRefused(reasons=(OPEN_PRODUCT,))
    if dossier.membership.role is not MembershipRole.OWNER:
        return SubmissionRefused(reasons=("Подать заявку может владелец компании",))
    if not dossier.readiness.can_submit:
        reasons = tuple(blocker.message for blocker in dossier.readiness.blockers)
        return SubmissionRefused(reasons=reasons or (NOT_ALLOWED_NOW,))
    return None


def _check(
    rt: Runtime, dossier: Dossier, submission: SubmissionRequest
) -> Approved | SubmissionRefused:
    refusal = _eligibility(dossier, submission.product_code)
    if refusal is not None:
        return refusal
    view = calculate_offers(rt.products, dossier, submission.need, rt.clock.now().date())
    if isinstance(view, OffersUnavailable):
        return SubmissionRefused(reasons=("Для расчёта нужна финансовая анкета",))
    verdict = next(
        (item for item in view.verdicts if item.product.code == submission.product_code), None
    )
    if isinstance(verdict, Suitable):
        return Approved(verdict=verdict, risk=view.score)
    reasons = verdict.reasons if isinstance(verdict, Unsuitable) else ("Такого продукта нет",)
    return SubmissionRefused(reasons=reasons)


def submit_application(rt: Runtime, user: User, submission: SubmissionRequest) -> SubmissionResult:
    dossier = load_dossier(rt, user, submission.company_id)
    if isinstance(dossier, NoAccess):
        return dossier
    with rt.storage.transaction() as repos:
        existing = repos.applications.find_by_key(submission.company_id, submission.request_key)
    if existing is not None:
        return ApplicationExists(application=existing)
    checked = _check(rt, dossier, submission)
    if isinstance(checked, SubmissionRefused):
        return checked
    return _create(rt, user, dossier, submission, checked)


def _application(
    rt: Runtime,
    user: User,
    dossier: Dossier,
    submission: SubmissionRequest,
    approved: Approved,
) -> Application:
    verdict = approved.verdict
    now = rt.clock.now()
    return Application(
        id=rt.ids.new_id(),
        company_id=submission.company_id,
        created_by=user.id,
        product_code=verdict.product.code,
        amount=verdict.amount,
        term=verdict.term,
        annual_rate=verdict.annual_rate,
        monthly_payment=verdict.monthly_payment,
        risk_points=approved.risk.points,
        risk_reasons=approved.risk.reasons,
        snapshot=tuple(
            SnapshotEntry(
                code=fact.code,
                value=fact.value,
                source=fact.source,
                trust=fact.trust,
                obtained_at=fact.obtained_at,
            )
            for fact in dossier.snapshot.facts
        ),
        status=ApplicationStatus.IN_PROCESSING,
        request_key=submission.request_key,
        created_at=now,
        updated_at=now,
    )


def _create(
    rt: Runtime,
    user: User,
    dossier: Dossier,
    submission: SubmissionRequest,
    approved: Approved,
) -> SubmissionResult:
    application = _application(rt, user, dossier, submission, approved)
    try:
        with rt.storage.transaction() as repos:
            repos.applications.add(application)
            summary = (
                f"Заявка подана: {verdict_title(approved)}, "
                f"{format_money(application.amount)} на {application.term.value} мес."
            )
            draft = AuditDraft(
                action=AuditAction.APPLICATION_SUBMITTED,
                summary=summary,
                application_id=application.id,
                company_id=application.company_id,
            )
            write_audit(repos, rt.ids, application.created_at, actor_of(user), draft)
    except DuplicateError:
        with rt.storage.transaction() as repos:
            existing = repos.applications.find_by_key(submission.company_id, submission.request_key)
        if existing is None:
            return SubmissionRefused(reasons=(OPEN_PRODUCT,))
        return ApplicationExists(application=existing)
    return ApplicationCreated(application=application)


def verdict_title(approved: Approved) -> str:
    return approved.verdict.product.title
