from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import IntEnum, StrEnum
from types import MappingProxyType
from uuid import UUID

from app.domain.base import require, value_object

type FactValue = str | int | bool

REGISTRY_TTL_DAYS = 30
BUREAU_TTL_DAYS = 30
STATUS_ACTIVE = "active"
STATUS_LIQUIDATED = "liquidated"
HISTORY_PRESENT = "present"
HISTORY_NONE = "none"


class SourceKind(StrEnum):
    CLIENT = "client"
    REGISTRY = "registry"
    BUREAU = "bureau"
    BANK = "bank"


class Trust(IntEnum):
    DECLARED = 1
    CONFIRMED = 2
    VERIFIED = 3


class FactKind(StrEnum):
    TEXT = "text"
    INTEGER = "integer"
    MONEY = "money"
    BOOLEAN = "boolean"
    DATE = "date"


class FactCode(StrEnum):
    LEGAL_NAME = "legal_name"
    REGISTRY_STATUS = "registry_status"
    REGISTRATION_DATE = "registration_date"
    MAIN_OKVED = "main_okved"
    LEGAL_ADDRESS_CITY = "legal_address_city"
    REGISTRY_HEAD_NAME = "registry_head_name"
    COMPANY_CONFIRMED = "company_confirmed"
    CLIENT_ROLE = "client_role"
    OPERATING_CITY = "operating_city"
    EMPLOYEES_COUNT = "employees_count"
    TAX_SYSTEM = "tax_system"
    REVENUE_12M = "revenue_12m"
    REVENUE_PREVIOUS_12M = "revenue_previous_12m"
    HAS_TAX_DEBT = "has_tax_debt"
    DECLARED_MONTHLY_PAYMENTS = "declared_monthly_payments"
    DECLARED_DEBT_BALANCE = "declared_debt_balance"
    MONTHLY_EXPENSES = "monthly_expenses"
    ACTIVE_LOANS_COUNT = "active_loans_count"
    CASH_RESERVE = "cash_reserve"
    LARGEST_CUSTOMER_SHARE = "largest_customer_share"
    LARGEST_SUPPLIER_SHARE = "largest_supplier_share"
    IMPORT_COST_SHARE = "import_cost_share"
    BUREAU_HISTORY = "bureau_history"
    BUREAU_SCORE = "bureau_score"
    BUREAU_DELINQUENCIES_12M = "bureau_delinquencies_12m"
    BUREAU_MONTHLY_PAYMENTS = "bureau_monthly_payments"
    BUREAU_DEBT_BALANCE = "bureau_debt_balance"


@value_object
class FactDefinition:
    code: FactCode
    title: str
    kind: FactKind
    ttl_days: int | None = None


_DEFINITIONS = (
    FactDefinition(
        code=FactCode.LEGAL_NAME,
        title="Название",
        kind=FactKind.TEXT,
        ttl_days=REGISTRY_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.REGISTRY_STATUS,
        title="Статус в реестре",
        kind=FactKind.TEXT,
        ttl_days=REGISTRY_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.REGISTRATION_DATE,
        title="Дата регистрации",
        kind=FactKind.DATE,
        ttl_days=REGISTRY_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.MAIN_OKVED,
        title="Основной ОКВЭД",
        kind=FactKind.TEXT,
        ttl_days=REGISTRY_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.LEGAL_ADDRESS_CITY,
        title="Город по юридическому адресу",
        kind=FactKind.TEXT,
        ttl_days=REGISTRY_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.REGISTRY_HEAD_NAME,
        title="Руководитель или предприниматель по реестру",
        kind=FactKind.TEXT,
        ttl_days=REGISTRY_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.COMPANY_CONFIRMED,
        title="Компания подтверждена клиентом",
        kind=FactKind.BOOLEAN,
    ),
    FactDefinition(code=FactCode.CLIENT_ROLE, title="Роль представителя", kind=FactKind.TEXT),
    FactDefinition(code=FactCode.OPERATING_CITY, title="Город ведения дел", kind=FactKind.TEXT),
    FactDefinition(
        code=FactCode.EMPLOYEES_COUNT,
        title="Число сотрудников",
        kind=FactKind.INTEGER,
    ),
    FactDefinition(code=FactCode.TAX_SYSTEM, title="Система налогообложения", kind=FactKind.TEXT),
    FactDefinition(code=FactCode.REVENUE_12M, title="Выручка за 12 месяцев", kind=FactKind.MONEY),
    FactDefinition(
        code=FactCode.REVENUE_PREVIOUS_12M,
        title="Выручка за предыдущие 12 месяцев",
        kind=FactKind.MONEY,
    ),
    FactDefinition(
        code=FactCode.HAS_TAX_DEBT,
        title="Задолженность по налогам",
        kind=FactKind.BOOLEAN,
    ),
    FactDefinition(
        code=FactCode.DECLARED_MONTHLY_PAYMENTS,
        title="Ежемесячные платежи по кредитам (со слов клиента)",
        kind=FactKind.MONEY,
    ),
    FactDefinition(
        code=FactCode.DECLARED_DEBT_BALANCE,
        title="Остаток долга по кредитам (со слов клиента)",
        kind=FactKind.MONEY,
    ),
    FactDefinition(
        code=FactCode.MONTHLY_EXPENSES,
        title="Расходы в месяц (со слов клиента)",
        kind=FactKind.MONEY,
    ),
    FactDefinition(
        code=FactCode.ACTIVE_LOANS_COUNT,
        title="Число действующих кредитов (со слов клиента)",
        kind=FactKind.INTEGER,
    ),
    FactDefinition(
        code=FactCode.CASH_RESERVE, title="Денежный резерв (со слов клиента)", kind=FactKind.MONEY
    ),
    FactDefinition(
        code=FactCode.LARGEST_CUSTOMER_SHARE,
        title="Доля крупнейшего клиента в выручке, % (со слов клиента)",
        kind=FactKind.INTEGER,
    ),
    FactDefinition(
        code=FactCode.LARGEST_SUPPLIER_SHARE,
        title="Доля крупнейшего поставщика в закупках, % (со слов клиента)",
        kind=FactKind.INTEGER,
    ),
    FactDefinition(
        code=FactCode.IMPORT_COST_SHARE,
        title="Доля импортных затрат, % (со слов клиента)",
        kind=FactKind.INTEGER,
    ),
    FactDefinition(
        code=FactCode.BUREAU_HISTORY,
        title="Кредитная история в БКИ",
        kind=FactKind.TEXT,
        ttl_days=BUREAU_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.BUREAU_SCORE,
        title="Кредитный рейтинг БКИ",
        kind=FactKind.INTEGER,
        ttl_days=BUREAU_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.BUREAU_DELINQUENCIES_12M,
        title="Просрочки за 12 месяцев",
        kind=FactKind.INTEGER,
        ttl_days=BUREAU_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.BUREAU_MONTHLY_PAYMENTS,
        title="Ежемесячные платежи по кредитам (БКИ)",
        kind=FactKind.MONEY,
        ttl_days=BUREAU_TTL_DAYS,
    ),
    FactDefinition(
        code=FactCode.BUREAU_DEBT_BALANCE,
        title="Остаток долга по кредитам (БКИ)",
        kind=FactKind.MONEY,
        ttl_days=BUREAU_TTL_DAYS,
    ),
)

FACT_DEFINITIONS = MappingProxyType({definition.code: definition for definition in _DEFINITIONS})


def definition_of(code: FactCode) -> FactDefinition:
    return FACT_DEFINITIONS[code]


def value_fits(kind: FactKind, value: FactValue) -> bool:
    match kind:
        case FactKind.TEXT:
            fits = isinstance(value, str) and bool(value)
        case FactKind.INTEGER:
            fits = isinstance(value, int) and not isinstance(value, bool)
        case FactKind.BOOLEAN:
            fits = isinstance(value, bool)
        case FactKind.MONEY:
            fits = isinstance(value, str) and _is_non_negative_decimal(value)
        case FactKind.DATE:
            fits = isinstance(value, str) and _is_iso_date(value)
    return fits


def _is_non_negative_decimal(raw: str) -> bool:
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return False
    return number.is_finite() and number >= 0


def _is_iso_date(raw: str) -> bool:
    try:
        date.fromisoformat(raw)
    except ValueError:
        return False
    return True


@value_object
class FactDraft:
    """Значение, которое источник сообщил о компании, ещё без идентификатора и времени."""

    code: FactCode
    value: FactValue
    source: SourceKind
    trust: Trust
    author_user_id: UUID | None = None

    def __post_init__(self) -> None:
        require(
            value_fits(definition_of(self.code).kind, self.value),
            f"Значение не подходит параметру «{definition_of(self.code).title}»",
        )


@value_object
class Fact:
    id: UUID
    company_id: UUID
    code: FactCode
    value: FactValue
    source: SourceKind
    trust: Trust
    obtained_at: datetime
    expires_at: datetime | None = None
    author_user_id: UUID | None = None

    def __post_init__(self) -> None:
        require(self.obtained_at.tzinfo is not None, "Время факта указывается с часовым поясом")
        require(
            self.expires_at is None
            or (self.expires_at.tzinfo is not None and self.expires_at > self.obtained_at),
            "Срок годности факта должен быть позже времени получения",
        )
        require(
            value_fits(definition_of(self.code).kind, self.value),
            f"Значение не подходит параметру «{definition_of(self.code).title}»",
        )
