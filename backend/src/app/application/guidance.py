"""Подсказки клиенту: план действий и смысл условий для бизнеса (проводник, разделы 1 и 10)."""

from collections.abc import Mapping
from decimal import Decimal
from types import MappingProxyType

from app.application.offers import OffersView
from app.domain.base import value_object
from app.domain.credit import (
    Application,
    ApplicationStatus,
    Product,
    SnapshotEntry,
    Suitable,
    Terms,
    Unsuitable,
)
from app.domain.facts import FactCode
from app.logic.decision import decision_input
from app.logic.guidance import (
    BusinessMeaning,
    PlanStep,
    business_meaning,
    offers_plan,
    rejection_plan,
    suitable_meaning,
)
from app.logic.scoring import find_monthly_revenue, monthly_obligations


@value_object
class OfferGuide:
    """Подсказки к карточке продукта: шаги, если не подходит, смысл условий, если подходит."""

    steps: tuple[PlanStep, ...]
    meaning: BusinessMeaning | None


@value_object
class ApplicationGuide:
    """Подсказки к странице заявки: план только у отказанной, смысл условий, если есть выручка."""

    plan: tuple[PlanStep, ...] | None
    meaning: BusinessMeaning | None
    offer_meaning: BusinessMeaning | None


def offers_guides(view: OffersView) -> Mapping[str, OfferGuide]:
    """Подсказки экрана подбора; ключ `verdict.key`: код у отказа, предложение у подходящего."""
    snapshot = view.dossier.snapshot
    revenue = find_monthly_revenue(snapshot)
    if revenue is None:
        return MappingProxyType({})
    obligations = monthly_obligations(snapshot)
    guides: dict[str, OfferGuide] = {}
    for verdict in view.verdicts:
        if isinstance(verdict, Unsuitable):
            steps = offers_plan(verdict, view.verdicts, view.need, view.score, revenue)
            guides[verdict.key] = OfferGuide(steps=steps, meaning=None)
        elif isinstance(verdict, Suitable):
            meaning = suitable_meaning(verdict, revenue, obligations)
            guides[verdict.key] = OfferGuide(steps=(), meaning=meaning)
    return MappingProxyType(guides)


def _entry_money(entries: tuple[SnapshotEntry, ...], code: FactCode) -> Decimal | None:
    value = next((entry.value for entry in entries if entry.code is code), None)
    return Decimal(str(value)) if value is not None else None


def _obligations(entries: tuple[SnapshotEntry, ...]) -> Decimal:
    bureau = _entry_money(entries, FactCode.BUREAU_MONTHLY_PAYMENTS)
    declared = _entry_money(entries, FactCode.DECLARED_MONTHLY_PAYMENTS)
    chosen = bureau if bureau is not None else declared
    return chosen if chosen is not None else Decimal(0)


def _terms_meaning(
    terms: Terms, product: Product, application: Application, revenue: Decimal
) -> BusinessMeaning | None:
    return business_meaning(terms, product, revenue, _obligations(application.snapshot))


def application_guide(application: Application, product: Product | None) -> ApplicationGuide:
    """Подсказки к заявке по её сохранённому снимку: данные не берутся из текущих фактов."""
    if product is None:
        return ApplicationGuide(plan=None, meaning=None, offer_meaning=None)
    data = decision_input(application, product)
    revenue = data.monthly_revenue
    plan = None
    if application.status is ApplicationStatus.REJECTED and revenue > 0:
        plan = rejection_plan(data, application.risk_reasons)
    offer = application.offer
    return ApplicationGuide(
        plan=plan,
        meaning=_terms_meaning(application.terms, product, application, revenue),
        offer_meaning=_terms_meaning(offer, product, application, revenue) if offer else None,
    )
