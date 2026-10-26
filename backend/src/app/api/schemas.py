"""Схемы JSON API (/api/v1): объекты-значения, из которых FastAPI строит OpenAPI.

Деньги передаются строкой в рублях («1000000.00»), чтобы не терять точность; время в ISO 8601 с
часовым поясом. Описание для человека: docs/architecture/api.md.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from app.domain.base import require, value_object

MAX_TEXT = 4000
MAX_SUBJECT = 120
MAX_REASON = 1000


@value_object
class ErrorOut:
    detail: str


@value_object
class RefusalOut:
    detail: str
    reasons: tuple[str, ...]


@value_object
class RegisterIn:
    email: str
    password: str
    last_name: str
    first_name: str
    patronymic: str = ""
    phone: str
    personal_data_consent: bool


@value_object
class LoginIn:
    email: str
    password: str


@value_object
class UserOut:
    id: UUID
    email: str
    full_name: str
    role: Literal["client", "credit_officer", "risk_manager", "support"]


@value_object
class TokenOut:
    token: str
    user: UserOut


@value_object
class InnIn:
    inn: str


@value_object
class CompanySummaryOut:
    id: UUID
    inn: str
    title: str
    can_submit: bool
    stop: str | None


@value_object
class BlockerOut:
    kind: str
    message: str


@value_object
class FactOut:
    code: str
    title: str
    value: str
    source: str


@value_object
class ReadinessOut:
    can_submit: bool
    offers_available: bool
    stop: str | None
    blockers: tuple[BlockerOut, ...]
    notices: tuple[str, ...]


@value_object
class DossierOut:
    id: UUID
    inn: str
    title: str
    is_owner: bool
    registry_state: str
    bureau_state: str
    bureau_consent: str
    has_open_application: bool
    readiness: ReadinessOut
    facts: tuple[FactOut, ...]


@value_object
class DetailsIn:
    role: Literal["director", "owner", "accountant", "other"] = "director"
    city: str
    employees: int
    tax_system: Literal["usn_income", "usn_income_expenses", "osno", "patent", "other"]


@value_object
class FinanceIn:
    revenue_12m: str
    revenue_previous_12m: str = ""
    has_tax_debt: bool = False
    has_loans: bool = True
    monthly_payments: str = "0"
    debt_balance: str = "0"
    monthly_expenses: str = ""
    active_loans: str = ""
    cash_reserve: str = ""
    customer_share: str = ""
    supplier_share: str = ""
    import_share: str = ""


@value_object
class ConsentIn:
    decision: Literal["give", "decline", "revoke"]


@value_object
class OfferOut:
    product_code: str
    title: str
    suitable: bool
    reasons: tuple[str, ...]
    annual_rate: str | None
    monthly_payment: str | None


@value_object
class OffersOut:
    amount: str
    term_months: int
    risk_points: int
    risk_grade: str
    risk_reasons: tuple[str, ...]
    provisional: bool
    offers: tuple[OfferOut, ...]


@value_object
class SubmissionIn:
    product_code: str
    amount: str
    term_months: int


@value_object
class SignIn:
    agree: bool


@value_object
class TermsOut:
    amount: str
    term_months: int
    annual_rate: str
    monthly_payment: str


@value_object
class ApplicationOut:
    id: UUID
    company_id: UUID
    company_title: str
    product_code: str
    status: str
    status_title: str
    next_step: str
    terms: TermsOut
    offer: TermsOut | None
    probability: int | None
    client_note: str | None
    risk_points: int
    created_at: datetime
    updated_at: datetime
    version: int


@value_object
class HistoryOut:
    at: datetime
    actor: str
    action: str
    summary: str
    reason: str | None


@value_object
class BankApplicationOut:
    application: ApplicationOut
    bank_status_title: str
    inn: str
    assignee: str | None
    risk_reasons: tuple[str, ...]
    decision_reasons: tuple[str, ...]
    suggested_amount: str | None
    history: tuple[HistoryOut, ...]


@value_object
class DecisionIn:
    outcome: Literal["approve", "reject", "counter"]
    note: str = ""
    amount: str | None = None
    term_months: int | None = None


@value_object
class TicketIn:
    topic: Literal["question", "name_correction"] = "question"
    subject: str
    text: str

    def __post_init__(self) -> None:
        require(0 < len(self.subject.strip()) <= MAX_SUBJECT, "Тема обращения от 1 до 120 знаков")
        require(0 < len(self.text.strip()) <= MAX_TEXT, "Сообщение от 1 до 4000 знаков")


@value_object
class MessageIn:
    text: str

    def __post_init__(self) -> None:
        require(0 < len(self.text.strip()) <= MAX_TEXT, "Сообщение от 1 до 4000 знаков")


@value_object
class MessageOut:
    id: UUID
    author: str
    author_kind: str
    text: str
    created_at: datetime
    attachment_id: UUID | None
    attachment_name: str | None


@value_object
class TicketOut:
    id: UUID
    topic: str
    subject: str
    status: str
    client: str
    assignee: str | None
    created_at: datetime
    messages: tuple[MessageOut, ...]


@value_object
class TicketSummaryOut:
    id: UUID
    topic: str
    subject: str
    status: str
    assignee_id: UUID | None
    created_at: datetime


@value_object
class NameCorrectionIn:
    last_name: str
    first_name: str
    patronymic: str = ""
    reason: str

    def __post_init__(self) -> None:
        require(0 < len(self.reason.strip()) <= MAX_REASON, "Основание от 1 до 1000 знаков")
