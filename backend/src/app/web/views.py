from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from uuid import UUID

from app.application.dossier import Dossier
from app.application.guidance import application_guide, offers_guides
from app.application.offers import OffersUnavailable, OffersView
from app.application.progress import ClientProgress
from app.application.queries import ApplicationCard
from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus, Product, Terms
from app.domain.facts import FactCode
from app.domain.lifecycle import ActorKind, can_move, is_open
from app.domain.money import KOPECK, Money
from app.logic.guidance import BusinessMeaning, PlanStep
from app.logic.readiness import BlockerKind, ConsentState, SourceState
from app.logic.snapshot import Snapshot
from app.logic.statement import StatementSummary
from app.web.labels import (
    CLIENT_STEPS,
    HISTORY_LABELS,
    STATUS_LABELS,
    STEP_OF_STATUS,
    WAITING_FOR_BANK,
    StatusLabel,
    client_status_label,
    date_text,
    money_text,
    role_label,
    tax_label,
)

LOADING_STATES = frozenset({SourceState.LOADING, SourceState.RETRYING, SourceState.NOT_REQUESTED})
YES = "yes"
NO = "no"


@value_object
class RegistryCard:
    name: str
    status_label: str
    registered: str
    okved: str
    city: str
    head_name: str


@value_object
class BureauSummary:
    history_label: str
    score: int | None
    delinquencies: int | None
    payments: str | None
    balance: str | None


@value_object
class DetailsValues:
    role: str
    city: str
    employees: str
    tax_system: str
    role_text: str
    tax_text: str


@value_object
class FinanceValues:
    revenue: str
    previous: str
    tax_debt: str
    has_loans: str
    payments: str
    balance: str
    expenses: str = ""
    active_loans: str = ""
    reserve: str = ""
    customer_share: str = ""
    supplier_share: str = ""
    import_share: str = ""


@value_object
class CompanyView:
    company_id: UUID
    inn: str
    title: str
    registry: RegistryCard | None
    confirmed: bool
    details: DetailsValues
    details_filled: bool
    finance: FinanceValues
    finance_filled: bool
    consent: ConsentState
    bureau: BureauSummary | None
    blockers: tuple[str, ...]
    notices: tuple[str, ...]
    stop: str | None
    registry_loading: bool
    registry_retrying: bool
    bureau_loading: bool
    offers_available: bool
    can_submit: bool
    name_mismatch: bool
    is_owner: bool
    has_open_application: bool
    open_product_codes: frozenset[str]

    @property
    def polling(self) -> bool:
        return self.stop is None and (self.registry_loading or self.bureau_loading)


def _plain(raw: str | None) -> str:
    if raw is None:
        return ""
    amount = Decimal(raw)
    return str(int(amount)) if amount == amount.to_integral_value() else str(amount)


def _registry_card(snapshot: Snapshot) -> RegistryCard | None:
    name = snapshot.find_text(FactCode.LEGAL_NAME)
    status = snapshot.find_text(FactCode.REGISTRY_STATUS)
    registered = snapshot.find_text(FactCode.REGISTRATION_DATE)
    if name is None or status is None or registered is None:
        return None
    return RegistryCard(
        name=name,
        status_label=STATUS_LABELS.get(status, status),
        registered=date_text(registered),
        okved=snapshot.find_text(FactCode.MAIN_OKVED) or "",
        city=snapshot.find_text(FactCode.LEGAL_ADDRESS_CITY) or "",
        head_name=snapshot.find_text(FactCode.REGISTRY_HEAD_NAME) or "",
    )


def _bureau_summary(snapshot: Snapshot) -> BureauSummary | None:
    history = snapshot.find_text(FactCode.BUREAU_HISTORY)
    if history is None:
        return None
    payments = snapshot.find_text(FactCode.BUREAU_MONTHLY_PAYMENTS)
    balance = snapshot.find_text(FactCode.BUREAU_DEBT_BALANCE)
    return BureauSummary(
        history_label=HISTORY_LABELS.get(history, history),
        score=snapshot.find_int(FactCode.BUREAU_SCORE),
        delinquencies=snapshot.find_int(FactCode.BUREAU_DELINQUENCIES_12M),
        payments=money_text(payments) if payments is not None else None,
        balance=money_text(balance) if balance is not None else None,
    )


def _details_values(snapshot: Snapshot, registry: RegistryCard | None) -> DetailsValues:
    role = snapshot.find_text(FactCode.CLIENT_ROLE) or ""
    employees = snapshot.find_int(FactCode.EMPLOYEES_COUNT)
    tax = snapshot.find_text(FactCode.TAX_SYSTEM) or ""
    city = snapshot.find_text(FactCode.OPERATING_CITY) or (registry.city if registry else "")
    return DetailsValues(
        role=role,
        city=city,
        employees="" if employees is None else str(employees),
        tax_system=tax,
        role_text=role_label(role) if role else "",
        tax_text=tax_label(tax) if tax else "",
    )


def _plain_int(value: int | None) -> str:
    return "" if value is None else str(value)


def _finance_values(snapshot: Snapshot) -> FinanceValues:
    tax_debt = snapshot.find_bool(FactCode.HAS_TAX_DEBT)
    declared = snapshot.find_text(FactCode.DECLARED_MONTHLY_PAYMENTS)
    payments = _plain(declared) if declared is not None else ""
    has_loans = NO if declared is not None and Decimal(declared) == 0 else YES
    return FinanceValues(
        revenue=_plain(snapshot.find_text(FactCode.REVENUE_12M)),
        previous=_plain(snapshot.find_text(FactCode.REVENUE_PREVIOUS_12M)),
        tax_debt="" if tax_debt is None else (YES if tax_debt else NO),
        has_loans="" if declared is None else has_loans,
        payments=payments,
        balance=_plain(snapshot.find_text(FactCode.DECLARED_DEBT_BALANCE)),
        expenses=_plain(snapshot.find_text(FactCode.MONTHLY_EXPENSES)),
        active_loans=_plain_int(snapshot.find_int(FactCode.ACTIVE_LOANS_COUNT)),
        reserve=_plain(snapshot.find_text(FactCode.CASH_RESERVE)),
        customer_share=_plain_int(snapshot.find_int(FactCode.LARGEST_CUSTOMER_SHARE)),
        supplier_share=_plain_int(snapshot.find_int(FactCode.LARGEST_SUPPLIER_SHARE)),
        import_share=_plain_int(snapshot.find_int(FactCode.IMPORT_COST_SHARE)),
    )


def build_company_view(dossier: Dossier) -> CompanyView:
    snapshot = dossier.snapshot
    readiness = dossier.readiness
    registry = _registry_card(snapshot)
    consent_given = dossier.consent is ConsentState.GIVEN
    return CompanyView(
        company_id=dossier.company.id,
        inn=dossier.company.inn.value,
        title=registry.name if registry else f"Компания, ИНН {dossier.company.inn.value}",
        registry=registry,
        confirmed=snapshot.find_bool(FactCode.COMPANY_CONFIRMED) is True,
        details=_details_values(snapshot, registry),
        details_filled=snapshot.find(FactCode.CLIENT_ROLE) is not None,
        finance=_finance_values(snapshot),
        finance_filled=snapshot.find(FactCode.REVENUE_12M) is not None,
        consent=dossier.consent,
        bureau=_bureau_summary(snapshot),
        blockers=tuple(blocker.message for blocker in readiness.blockers),
        notices=readiness.notices,
        stop=readiness.stop.message if readiness.stop else None,
        registry_loading=registry is None and dossier.registry in LOADING_STATES,
        registry_retrying=registry is None and dossier.registry is SourceState.RETRYING,
        bureau_loading=consent_given
        and snapshot.find(FactCode.BUREAU_HISTORY) is None
        and dossier.bureau in LOADING_STATES,
        offers_available=readiness.offers_available,
        can_submit=readiness.can_submit,
        name_mismatch=any(
            b.kind is BlockerKind.REPRESENTATIVE_MISMATCH for b in readiness.blockers
        ),
        is_owner=dossier.is_owner,
        has_open_application=dossier.has_open_application,
        open_product_codes=dossier.open_product_codes,
    )


@value_object
class Step:
    label: str
    state: str


@value_object
class PlanItem:
    """Шаг плана для страницы: текст и ссылка на подбор с подставленными суммой и сроком."""

    text: str
    href: str | None


def plan_items(steps: tuple[PlanStep, ...], company_id: UUID) -> tuple[PlanItem, ...]:
    return tuple(
        PlanItem(
            text=step.text,
            href=(
                f"/companies/{company_id}/offers"
                f"?amount={int(step.target.amount.amount)}&term={step.target.term.value}"
                if step.target is not None
                else None
            ),
        )
        for step in steps
    )


@value_object
class OfferGuideView:
    steps: tuple[PlanItem, ...]
    meaning: BusinessMeaning | None


def plan_guides(
    result: OffersView | OffersUnavailable, company_id: UUID
) -> Mapping[str, OfferGuideView]:
    """Подсказки по карточкам продуктов экрана подбора; ключ — код продукта."""
    if not isinstance(result, OffersView):
        return MappingProxyType({})
    return MappingProxyType(
        {
            code: OfferGuideView(steps=plan_items(guide.steps, company_id), meaning=guide.meaning)
            for code, guide in offers_guides(result).items()
        }
    )


MAX_SHARED_STEPS = 4
MAX_NAMED_PRODUCTS = 2
GUIDE_PREFIX = "В границах продукта: "
GUIDE_HINT = " Ориентир: "
MAX_HEADLINE = 60


def split_step(text: str) -> tuple[str, str]:
    """Заголовок и пояснение шага: «Снизьте сумму до X: платёж войдёт в 40%» → две части."""
    if text.startswith(GUIDE_PREFIX) and GUIDE_HINT in text:
        bounds, _, target = text.partition(GUIDE_HINT)
        return f"Попробуйте {target.rstrip('.')}", "У продукта " + bounds.removeprefix(GUIDE_PREFIX)
    head, separator, tail = text.partition(": ")
    if separator and len(head) <= MAX_HEADLINE:
        return head, tail.rstrip(".")
    return text, ""


@value_object
class SharedStep:
    """Шаг плана для общего блока: одинаковые шаги разных продуктов склеены."""

    text: str
    href: str | None
    products: tuple[str, ...]
    for_all: bool

    @property
    def headline(self) -> str:
        return split_step(self.text)[0]

    @property
    def detail(self) -> str:
        return split_step(self.text)[1]

    @property
    def scope(self) -> str:
        """Для каких кредитов шаг: названия, если их мало, иначе число."""
        if len(self.products) <= MAX_NAMED_PRODUCTS:
            return ", ".join(self.products)
        return f"{len(self.products)} кредитов"


def shared_plan(
    guides: Mapping[str, OfferGuideView],
    titles: Mapping[str, str],
    shown: tuple[str, ...],
) -> tuple[SharedStep, ...]:
    """Самые полезные шаги по неподходящим кредитам на экране, без повторов: не больше четырёх."""
    merged: dict[tuple[str, str | None], list[str]] = {}
    with_steps = [code for code in shown if code in guides and guides[code].steps]
    for code in with_steps:
        for item in guides[code].steps:
            merged.setdefault((item.text, item.href), []).append(titles.get(code, code))
    steps = [
        SharedStep(
            text=text, href=href, products=tuple(names), for_all=len(names) == len(with_steps)
        )
        for (text, href), names in merged.items()
    ]
    steps.sort(key=lambda step: -len(step.products))
    return tuple(steps[:MAX_SHARED_STEPS])


@value_object
class Totals:
    total: Money
    overpayment: Money


@value_object
class ApplicationView:
    application: Application
    company_id: UUID
    title: str
    product_title: str
    status: StatusLabel
    steps: tuple[Step, ...]
    polling: bool
    totals: Totals
    offer_totals: Totals | None
    contract_number: str
    can_withdraw: bool
    is_owner: bool
    extended: bool
    plan: tuple[PlanItem, ...] | None = None
    meaning: BusinessMeaning | None = None
    offer_meaning: BusinessMeaning | None = None
    progress: ClientProgress | None = None
    instant: Money | None = None

    @property
    def a(self) -> Application:
        return self.application

    @property
    def is_calculating(self) -> bool:
        return self.application.status is ApplicationStatus.IN_PROCESSING

    @property
    def shows_probability(self) -> bool:
        manual = self.application.status is ApplicationStatus.MANUAL_REVIEW
        return manual and self.application.probability is not None

    @property
    def shows_note(self) -> bool:
        waiting = {
            ApplicationStatus.IN_PROCESSING,
            ApplicationStatus.MANUAL_REVIEW,
            ApplicationStatus.WITHDRAWN,
        }
        return bool(self.application.client_note) and self.application.status not in waiting

    @property
    def has_offer(self) -> bool:
        return self.application.offer is not None and self.is_owner

    @property
    def can_sign(self) -> bool:
        approved = self.application.status is ApplicationStatus.APPROVED
        return approved and self.is_owner and self.extended

    @property
    def calculating_text(self) -> str:
        if self.extended:
            return "Рассчитываем вероятность одобрения…"
        return "Заявка принята и передаётся специалисту…"

    @property
    def is_stopped(self) -> bool:
        return self.application.status in {ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN}


def totals_of(terms: Terms) -> Totals:
    total = (terms.monthly_payment.amount * terms.term.value).quantize(KOPECK)
    return Totals(
        total=Money(amount=total),
        overpayment=Money(amount=max(total - terms.amount.amount, Decimal(0))),
    )


def _steps(status: ApplicationStatus, *, extended: bool) -> tuple[Step, ...]:
    labels = CLIENT_STEPS if extended else CLIENT_STEPS[:3]
    current = STEP_OF_STATUS[status]
    stopped = status in {ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN}
    finished = status is ApplicationStatus.DISBURSED

    def state(index: int) -> str:
        if index < current or finished:
            return "done"
        if index == current:
            return "stopped" if stopped else "current"
        return "todo"

    return tuple(Step(label=label, state=state(i)) for i, label in enumerate(labels))


def product_title(products: tuple[Product, ...], code: str) -> str:
    return next((p.display_title for p in products if p.code == code), code)


def build_application_view(
    card: ApplicationCard,
    products: tuple[Product, ...],
    *,
    extended: bool,
    progress: ClientProgress | None = None,
    instant: Money | None = None,
) -> ApplicationView:
    application = card.application
    offer = application.offer
    guide = application_guide(
        application, next((p for p in products if p.code == application.product_code), None)
    )
    return ApplicationView(
        application=application,
        company_id=card.company.id,
        title=card.title,
        product_title=product_title(products, application.product_code),
        status=client_status_label(application.status, extended=extended),
        steps=_steps(application.status, extended=extended),
        polling=application.status in WAITING_FOR_BANK,
        totals=totals_of(application.terms),
        offer_totals=totals_of(offer) if offer else None,
        contract_number=f"КД-{application.created_at:%Y}-{application.id.hex[:8].upper()}",
        can_withdraw=card.is_owner
        and is_open(application.status, extended=extended)
        and can_move(application.status, ApplicationStatus.WITHDRAWN, ActorKind.CLIENT),
        is_owner=card.is_owner,
        extended=extended,
        plan=plan_items(guide.plan, card.company.id) if guide.plan is not None else None,
        meaning=guide.meaning,
        offer_meaning=guide.offer_meaning,
        progress=progress,
        instant=instant,
    )


MONTH_SHORT = ("янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
MONTH_FULL = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)
FULL_HEIGHT = 100


@value_object
class Bar:
    """Столбик графика выручки: подпись месяца, сумма и высота в процентах от наибольшего."""

    month: date
    short: str
    full: str
    value: Money
    height: int
    labelled: bool


def revenue_bars(summary: StatementSummary) -> tuple[Bar, ...]:
    """Подписаны только наибольший и последний месяцы: остальное видно при наведении и в таблице."""
    values = [money.amount for _month, money in summary.monthly_revenue]
    top = max(values, default=Decimal(0))
    peak = values.index(top) if top > 0 else -1
    last = len(values) - 1
    return tuple(
        Bar(
            month=month,
            short=MONTH_SHORT[month.month - 1],
            full=f"{MONTH_FULL[month.month - 1]} {month.year}",
            value=money,
            height=int(money.amount * FULL_HEIGHT / top) if top > 0 else 0,
            labelled=index in {peak, last},
        )
        for index, (month, money) in enumerate(summary.monthly_revenue)
    )


def statement_values(summary: StatementSummary, current: FinanceValues) -> FinanceValues:
    """Поля анкеты по выписке; налоговый долг и остаток долга выписка не знает — они прежние."""

    def rubles(money: Money | None, fallback: str) -> str:
        return str(int(money.amount)) if money is not None else fallback

    return FinanceValues(
        revenue=rubles(summary.revenue_12m, current.revenue),
        previous=rubles(summary.revenue_previous_12m, current.previous),
        tax_debt=current.tax_debt,
        has_loans="yes" if summary.has_loans else "no",
        payments=rubles(summary.monthly_loan_payments, "") if summary.has_loans else "",
        balance=current.balance,
    )
