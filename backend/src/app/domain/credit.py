from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from app.domain.base import require, value_object
from app.domain.facts import FactCode, FactValue, SourceKind, Trust
from app.domain.money import Money, TermMonths

MIN_POINTS = 0
MAX_POINTS = 100
LOW_RISK_FROM = 70
MEDIUM_RISK_FROM = 40
MAX_RATE = Decimal(100)


class RiskGrade(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@value_object
class RiskScore:
    """Оценка риска заявителя: 0–100, чем больше, тем надёжнее; с причинами оценки."""

    points: int
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        require(MIN_POINTS <= self.points <= MAX_POINTS, "Оценка от 0 до 100")

    @property
    def grade(self) -> RiskGrade:
        if self.points >= LOW_RISK_FROM:
            return RiskGrade.LOW
        if self.points >= MEDIUM_RISK_FROM:
            return RiskGrade.MEDIUM
        return RiskGrade.HIGH


@value_object
class Product:
    code: str
    title: str
    description: str
    min_amount: Money
    max_amount: Money
    min_term: TermMonths
    max_term: TermMonths
    base_rate: Decimal
    min_score: int
    auto_approve_limit: Money
    weight: int = 1
    bank: str = "Гамма кредитование"
    reference: str = ""
    partner: bool = False
    source_url: str = ""
    checked_on: date | None = None

    @property
    def display_title(self) -> str:
        """Название для списков: у программ других банков с названием банка."""
        return f"{self.bank}: {self.title}" if self.partner else self.title

    def __post_init__(self) -> None:
        require(bool(self.code) and bool(self.title), "У продукта есть код и название")
        require(
            self.min_amount.amount <= self.max_amount.amount, "Сумма: минимум не больше максимума"
        )
        require(self.min_term.value <= self.max_term.value, "Срок: минимум не больше максимума")
        require(Decimal(0) <= self.base_rate <= MAX_RATE, "Ставка от 0 до 100 процентов годовых")
        require(MIN_POINTS <= self.min_score <= MAX_POINTS, "Порог оценки от 0 до 100")
        require(self.weight >= 1, "Вес продукта в кредитном лимите не меньше 1")
        require(
            self.auto_approve_limit.amount <= self.max_amount.amount,
            "Лимит автоматического одобрения не больше максимальной суммы",
        )

    def fits(self, amount: Money, term: TermMonths) -> bool:
        within_amount = self.min_amount.amount <= amount.amount <= self.max_amount.amount
        return within_amount and self.min_term.value <= term.value <= self.max_term.value


@value_object
class NeedRequest:
    """Параметры расчёта, которые клиент двигает ползунками; к фактам о компании не относятся."""

    amount: Money
    term: TermMonths
    amount_min: Money | None = None
    term_min: TermMonths | None = None

    def __post_init__(self) -> None:
        if self.amount_min is not None:
            require(self.amount_min.amount <= self.amount.amount, "Сумма «от» не больше суммы «до»")
        if self.term_min is not None:
            require(self.term_min.value <= self.term.value, "Срок «от» не больше срока «до»")

    @property
    def is_range(self) -> bool:
        """Клиент задал диапазон «от — до»; иначе сумма и срок точные."""
        return self.amount_min is not None or self.term_min is not None


@value_object
class Suitable:
    product: Product
    amount: Money
    term: TermMonths
    annual_rate: Decimal
    monthly_payment: Money

    @property
    def key(self) -> str:
        """Одно предложение: у продукта в диапазоне их несколько, на разные суммы."""
        return f"{self.product.code}:{int(self.amount.amount)}:{self.term.value}"


@value_object
class Unsuitable:
    product: Product
    reasons: tuple[str, ...]

    @property
    def key(self) -> str:
        return self.product.code

    def __post_init__(self) -> None:
        require(len(self.reasons) > 0, "Отказ без причины не бывает")


type OfferVerdict = Suitable | Unsuitable


class ApplicationStatus(StrEnum):
    """Состояния заявки: docs/architecture/state-machine.md."""

    IN_PROCESSING = "in_processing"
    MANUAL_REVIEW = "manual_review"
    COUNTER_OFFER = "counter_offer"
    APPROVED = "approved"
    REJECTED = "rejected"
    SIGNED = "signed"
    DISBURSED = "disbursed"
    WITHDRAWN = "withdrawn"


MAX_PROBABILITY = 100


@value_object
class Terms:
    """Условия кредита: сумма, срок, ставка и платёж."""

    amount: Money
    term: TermMonths
    annual_rate: Decimal
    monthly_payment: Money

    def __post_init__(self) -> None:
        require(Decimal(0) <= self.annual_rate <= MAX_RATE, "Ставка от 0 до 100 процентов годовых")


@value_object
class SnapshotEntry:
    code: FactCode
    value: FactValue
    source: SourceKind
    trust: Trust
    obtained_at: datetime


@value_object
class Application:
    id: UUID
    company_id: UUID
    created_by: UUID
    product_code: str
    amount: Money
    term: TermMonths
    annual_rate: Decimal
    monthly_payment: Money
    risk_points: int
    risk_reasons: tuple[str, ...]
    snapshot: tuple[SnapshotEntry, ...]
    status: ApplicationStatus
    request_key: str
    created_at: datetime
    updated_at: datetime
    version: int = 1
    probability: int | None = None
    client_note: str | None = None
    assignee_id: UUID | None = None
    offer: Terms | None = None
    decision_terms: Terms | None = None

    def __post_init__(self) -> None:
        require(self.created_at.tzinfo is not None, "Время создания указывается с часовым поясом")
        require(self.updated_at.tzinfo is not None, "Время изменения указывается с часовым поясом")
        require(bool(self.request_key), "У заявки есть ключ повторной отправки")
        require(MIN_POINTS <= self.risk_points <= MAX_POINTS, "Оценка от 0 до 100")
        require(self.version >= 1, "Версия заявки начинается с 1")
        require(
            self.probability is None or 0 <= self.probability <= MAX_PROBABILITY,
            "Вероятность одобрения от 0 до 100 процентов",
        )
        require(
            (self.offer is not None) == (self.status is ApplicationStatus.COUNTER_OFFER),
            "Встречное предложение есть только в состоянии «другие условия»",
        )

    @property
    def terms(self) -> Terms:
        return Terms(
            amount=self.amount,
            term=self.term,
            annual_rate=self.annual_rate,
            monthly_payment=self.monthly_payment,
        )
