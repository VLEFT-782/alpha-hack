"""Перевод объектов предметной области в схемы JSON API."""

from app.api.schemas import (
    ApplicationOut,
    BankApplicationOut,
    BlockerOut,
    DossierOut,
    FactOut,
    HistoryOut,
    MessageOut,
    OfferOut,
    OffersOut,
    ReadinessOut,
    TermsOut,
    TicketOut,
    TicketSummaryOut,
    UserOut,
)
from app.application.dossier import Dossier
from app.application.offers import OffersView
from app.application.review import BankCard, HistoryLine
from app.application.support import TicketView
from app.domain.credit import Application, ApplicationStatus, OfferVerdict, Suitable, Terms
from app.domain.dossier import User
from app.domain.facts import definition_of
from app.domain.support import Ticket
from app.web.labels import (
    AUDIT_LABELS,
    BANK_STATUS,
    GRADE_LABELS,
    client_status_label,
    fact_value_text,
)
from app.web.views import build_company_view


def user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id, email=user.email.value, full_name=user.name.full, role=user.role.value
    )


def dossier_out(dossier: Dossier) -> DossierOut:
    view = build_company_view(dossier)
    readiness = dossier.readiness
    return DossierOut(
        id=dossier.company.id,
        inn=dossier.company.inn.value,
        title=view.title,
        is_owner=dossier.is_owner,
        registry_state=dossier.registry.value,
        bureau_state=dossier.bureau.value,
        bureau_consent=dossier.consent.value,
        has_open_application=dossier.has_open_application,
        readiness=ReadinessOut(
            can_submit=readiness.can_submit,
            offers_available=readiness.offers_available,
            stop=readiness.stop.message if readiness.stop else None,
            blockers=tuple(
                BlockerOut(kind=b.kind.value, message=b.message) for b in readiness.blockers
            ),
            notices=tuple(readiness.notices),
        ),
        facts=tuple(
            FactOut(
                code=fact.code.value,
                title=definition_of(fact.code).title,
                value=fact_value_text(fact.code, fact.value),
                source=fact.source.value,
            )
            for fact in dossier.snapshot.facts
        ),
    )


def _offer_out(verdict: OfferVerdict) -> OfferOut:
    if isinstance(verdict, Suitable):
        return OfferOut(
            product_code=verdict.product.code,
            title=verdict.product.title,
            suitable=True,
            reasons=(),
            annual_rate=str(verdict.annual_rate),
            monthly_payment=verdict.monthly_payment.text(),
        )
    return OfferOut(
        product_code=verdict.product.code,
        title=verdict.product.title,
        suitable=False,
        reasons=tuple(verdict.reasons),
        annual_rate=None,
        monthly_payment=None,
    )


def offers_out(view: OffersView) -> OffersOut:
    return OffersOut(
        amount=view.need.amount.text(),
        term_months=view.need.term.value,
        risk_points=view.score.points,
        risk_grade=GRADE_LABELS[view.score.grade],
        risk_reasons=tuple(view.score.reasons),
        provisional=not view.dossier.readiness.can_submit,
        offers=tuple(_offer_out(verdict) for verdict in view.verdicts),
    )


def terms_out(terms: Terms) -> TermsOut:
    return TermsOut(
        amount=terms.amount.text(),
        term_months=terms.term.value,
        annual_rate=str(terms.annual_rate),
        monthly_payment=terms.monthly_payment.text(),
    )


def application_out(application: Application, title: str, *, extended: bool) -> ApplicationOut:
    label = client_status_label(application.status, extended=extended)
    return ApplicationOut(
        id=application.id,
        company_id=application.company_id,
        company_title=title,
        product_code=application.product_code,
        status=application.status.value,
        status_title=label.title,
        next_step=label.next_step,
        terms=terms_out(application.terms),
        offer=terms_out(application.offer) if application.offer else None,
        probability=application.probability
        if application.status is ApplicationStatus.MANUAL_REVIEW
        else None,
        client_note=application.client_note,
        risk_points=application.risk_points,
        created_at=application.created_at,
        updated_at=application.updated_at,
        version=application.version,
    )


def history_out(line: HistoryLine) -> HistoryOut:
    event = line.event
    return HistoryOut(
        at=event.at,
        actor=line.actor_label,
        action=AUDIT_LABELS[event.action],
        summary=event.summary,
        reason=event.reason,
    )


def bank_out(card: BankCard) -> BankApplicationOut:
    application = card.application
    return BankApplicationOut(
        application=application_out(application, card.title, extended=card.extended),
        bank_status_title=BANK_STATUS[application.status].title,
        inn=card.company.inn.value,
        assignee=card.assignee_name,
        risk_reasons=tuple(application.risk_reasons),
        decision_reasons=tuple(card.decision.bank_reasons) if card.decision else (),
        suggested_amount=card.suggestion.text() if card.suggestion else None,
        history=tuple(history_out(line) for line in card.history),
    )


def ticket_summary_out(ticket: Ticket) -> TicketSummaryOut:
    return TicketSummaryOut(
        id=ticket.id,
        topic=ticket.topic.value,
        subject=ticket.subject,
        status=ticket.status.value,
        assignee_id=ticket.assignee_id,
        created_at=ticket.created_at,
    )


def ticket_out(view: TicketView) -> TicketOut:
    ticket = view.ticket
    return TicketOut(
        id=ticket.id,
        topic=ticket.topic.value,
        subject=ticket.subject,
        status=ticket.status.value,
        client=view.client.name.full,
        assignee=view.assignee_name,
        created_at=ticket.created_at,
        messages=tuple(
            MessageOut(
                id=line.message.id,
                author=line.author_label,
                author_kind=line.message.author_kind.value,
                text=line.message.text,
                created_at=line.message.created_at,
                attachment_id=line.attachment.id if line.attachment else None,
                attachment_name=line.attachment.filename if line.attachment else None,
            )
            for line in view.lines
        ),
    )
