from datetime import datetime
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

    def __post_init__(self) -> None:
        require(bool(self.code) and bool(self.title), "У продукта есть код и название")
        require(
            self.min_amount.amount <= self.max_amount.amount, "Сумма: минимум не больше максимума"
        )
        require(self.min_term.value <= self.max_term.value, "Срок: минимум не больше максимума")
        require(Decimal(0) <= self.base_rate <= MAX_RATE, "Ставка от 0 до 100 процентов годовых")
        require(MIN_POINTS <= self.min_score <= MAX_POINTS, "Порог оценки от 0 до 100")


@value_object
class NeedRequest:
    """Параметры расчёта, которые клиент двигает ползунками; к фактам о компании не относятся."""

    amount: Money
    term: TermMonths


@value_object
class Suitable:
    product: Product
    amount: Money
    term: TermMonths
    annual_rate: Decimal
    monthly_payment: Money


@value_object
class Unsuitable:
    product: Product
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        require(len(self.reasons) > 0, "Отказ без причины не бывает")


type OfferVerdict = Suitable | Unsuitable


class ApplicationStatus(StrEnum):
    IN_PROCESSING = "in_processing"
    APPROVED = "approved"
    REJECTED = "rejected"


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
    snapshot: tuple[SnapshotEntry, ...]
    status: ApplicationStatus
    request_key: str
    created_at: datetime
    assigned_to: UUID | None = None

    def __post_init__(self) -> None:
        require(self.created_at.tzinfo is not None, "Время создания указывается с часовым поясом")
        require(bool(self.request_key), "У заявки есть ключ повторной отправки")
        require(MIN_POINTS <= self.risk_points <= MAX_POINTS, "Оценка от 0 до 100")
