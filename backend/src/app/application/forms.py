from decimal import Decimal

from app.domain.base import InvariantError, require, value_object
from app.domain.dossier import MAX_CITY_LENGTH, MAX_EMPLOYEES, ParticipantRole, TaxSystem
from app.domain.money import Money, parse_money


@value_object
class CompanyDetails:
    role: ParticipantRole
    city: str
    employees: int
    tax_system: TaxSystem

    def __post_init__(self) -> None:
        require(0 < len(self.city) <= MAX_CITY_LENGTH, "Укажите город ведения дел")
        require(0 <= self.employees <= MAX_EMPLOYEES, "Число сотрудников от 0 до 1 000 000")


@value_object
class RawCompanyDetails:
    role: str
    city: str
    employees: str
    tax_system: str


def _parse_enum[E: (ParticipantRole, TaxSystem)](kind: type[E], raw: str, message: str) -> E:
    try:
        return kind(raw)
    except ValueError as error:
        raise InvariantError(message) from error


def parse_company_details(raw: RawCompanyDetails) -> CompanyDetails:
    try:
        employees = int(raw.employees.strip())
    except ValueError as error:
        raise InvariantError("Число сотрудников введите цифрами") from error
    return CompanyDetails(
        role=_parse_enum(ParticipantRole, raw.role, "Выберите вашу роль в компании"),
        city=raw.city.strip(),
        employees=employees,
        tax_system=_parse_enum(TaxSystem, raw.tax_system, "Выберите систему налогообложения"),
    )


@value_object
class FinanceData:
    revenue_12m: Money
    revenue_previous_12m: Money | None
    has_tax_debt: bool
    monthly_payments: Money
    debt_balance: Money


@value_object
class RawFinanceForm:
    revenue_12m: str
    revenue_previous_12m: str
    has_tax_debt: str
    has_loans: str
    monthly_payments: str
    debt_balance: str


YES = "yes"
NO = "no"


def _parse_yes_no(raw: str, message: str) -> bool:
    require(raw in {YES, NO}, message)
    return raw == YES


def parse_finance(raw: RawFinanceForm) -> FinanceData:
    has_loans = _parse_yes_no(raw.has_loans, "Ответьте, есть ли у вас действующие кредиты")
    previous = raw.revenue_previous_12m.strip()
    return FinanceData(
        revenue_12m=parse_money(raw.revenue_12m),
        revenue_previous_12m=parse_money(previous) if previous else None,
        has_tax_debt=_parse_yes_no(raw.has_tax_debt, "Ответьте, есть ли задолженность по налогам"),
        monthly_payments=parse_money(raw.monthly_payments)
        if has_loans
        else Money(amount=Decimal(0)),
        debt_balance=parse_money(raw.debt_balance) if has_loans else Money(amount=Decimal(0)),
    )
