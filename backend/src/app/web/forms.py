from collections.abc import Callable
from decimal import Decimal, DecimalException, InvalidOperation
from typing import Annotated

from fastapi import Depends, File, Form, Query, UploadFile

from app.application.accounts import Password, RegistrationData
from app.application.forms import RawCompanyDetails, RawFinanceForm
from app.application.offers import NeedBounds, default_need
from app.application.policy import PolicyDraft
from app.application.support import Upload
from app.application.whatif import WhatIf
from app.domain.base import InvariantError, value_object
from app.domain.credit import NeedRequest, Product
from app.domain.identity import (
    Email,
    Inn,
    parse_email,
    parse_inn,
    parse_person_name,
    parse_phone,
)
from app.domain.money import Money, TermMonths
from app.domain.policy import MAX_SHARE, MIN_SHARE, PolicyParams
from app.domain.support import MAX_ATTACHMENT_BYTES
from app.logic.offers import OfferFilter, OfferSort
from app.logic.statement import MAX_STATEMENT_BYTES

CHECKED = "on"
SUITABLE_ONLY = "suitable"


class FieldError(Exception):
    """Поле формы заполнено неверно; message показывается клиенту."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def guard[T](field: str, make: Callable[[], T]) -> T:
    try:
        return make()
    except InvariantError as error:
        raise FieldError(field, str(error)) from error


@value_object
class RegistrationForm:
    token: str
    email: str
    password: str
    last_name: str
    first_name: str
    patronymic: str
    phone: str
    consent: str


def registration_form(  # noqa: PLR0913 — поля формы перечисляются в сигнатуре зависимости
    *,
    form_token: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    last_name: Annotated[str, Form()] = "",
    first_name: Annotated[str, Form()] = "",
    patronymic: Annotated[str, Form()] = "",
    phone: Annotated[str, Form()] = "",
    consent: Annotated[str, Form()] = "",
) -> RegistrationForm:
    return RegistrationForm(
        token=form_token,
        email=email,
        password=password,
        last_name=last_name,
        first_name=first_name,
        patronymic=patronymic,
        phone=phone,
        consent=consent,
    )


def parse_registration(form: RegistrationForm) -> RegistrationData:
    email = guard("email", lambda: parse_email(form.email))
    password = guard("password", lambda: Password(value=form.password))
    name = guard(
        "name", lambda: parse_person_name(form.last_name, form.first_name, form.patronymic)
    )
    phone = guard("phone", lambda: parse_phone(form.phone))
    if form.consent != CHECKED:
        raise FieldError("consent", "Нужно согласие на обработку персональных данных")
    return RegistrationData(email=email, password=password, name=name, phone=phone)


@value_object
class LoginForm:
    token: str
    email: str
    password: str


def login_form(
    *,
    form_token: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
) -> LoginForm:
    return LoginForm(token=form_token, email=email, password=password)


def parse_login_email(form: LoginForm) -> Email:
    return guard("email", lambda: parse_email(form.email))


@value_object
class CsrfForm:
    csrf: str


def csrf_form(csrf: Annotated[str, Form()] = "") -> CsrfForm:
    return CsrfForm(csrf=csrf)


@value_object
class InnForm:
    csrf: str
    inn: str


def inn_form(
    csrf: Annotated[str, Form()] = "",
    inn: Annotated[str, Form()] = "",
) -> InnForm:
    return InnForm(csrf=csrf, inn=inn)


def parse_inn_field(form: InnForm) -> Inn:
    return guard("inn", lambda: parse_inn(form.inn))


@value_object
class DetailsForm:
    csrf: str
    raw: RawCompanyDetails


def details_form(
    *,
    csrf: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "",
    city: Annotated[str, Form()] = "",
    employees: Annotated[str, Form()] = "",
    tax_system: Annotated[str, Form()] = "",
) -> DetailsForm:
    raw = RawCompanyDetails(role=role, city=city, employees=employees, tax_system=tax_system)
    return DetailsForm(csrf=csrf, raw=raw)


@value_object
class FinanceForm:
    csrf: str
    raw: RawFinanceForm


def finance_form(  # noqa: PLR0913 — поля формы перечисляются в сигнатуре зависимости
    *,
    csrf: Annotated[str, Form()] = "",
    revenue_12m: Annotated[str, Form()] = "",
    revenue_previous_12m: Annotated[str, Form()] = "",
    has_tax_debt: Annotated[str, Form()] = "",
    has_loans: Annotated[str, Form()] = "",
    monthly_payments: Annotated[str, Form()] = "",
    debt_balance: Annotated[str, Form()] = "",
    monthly_expenses: Annotated[str, Form()] = "",
    active_loans: Annotated[str, Form()] = "",
    cash_reserve: Annotated[str, Form()] = "",
    customer_share: Annotated[str, Form()] = "",
    supplier_share: Annotated[str, Form()] = "",
    import_share: Annotated[str, Form()] = "",
) -> FinanceForm:
    raw = RawFinanceForm(
        revenue_12m=revenue_12m,
        revenue_previous_12m=revenue_previous_12m,
        has_tax_debt=has_tax_debt,
        has_loans=has_loans,
        monthly_payments=monthly_payments,
        debt_balance=debt_balance,
        monthly_expenses=monthly_expenses,
        active_loans=active_loans,
        cash_reserve=cash_reserve,
        customer_share=customer_share,
        supplier_share=supplier_share,
        import_share=import_share,
    )
    return FinanceForm(csrf=csrf, raw=raw)


@value_object
class ConsentForm:
    csrf: str
    decision: str


def consent_form(
    csrf: Annotated[str, Form()] = "",
    decision: Annotated[str, Form()] = "",
) -> ConsentForm:
    return ConsentForm(csrf=csrf, decision=decision)


@value_object
class SubmissionForm:
    csrf: str
    product_code: str
    amount: str
    term: str
    request_key: str


def submission_form(
    *,
    csrf: Annotated[str, Form()] = "",
    product_code: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
    term: Annotated[str, Form()] = "",
    request_key: Annotated[str, Form()] = "",
) -> SubmissionForm:
    return SubmissionForm(
        csrf=csrf,
        product_code=product_code,
        amount=amount,
        term=term,
        request_key=request_key,
    )


def parse_need_strict(amount: str, term: str) -> NeedRequest:
    def make_amount() -> Money:
        try:
            return Money(amount=Decimal(amount))
        except InvalidOperation as error:
            raise InvariantError("Сумма указана неверно") from error

    def make_term() -> TermMonths:
        try:
            return TermMonths(value=int(term))
        except ValueError as error:
            raise InvariantError("Срок указан неверно") from error

    return NeedRequest(amount=guard("amount", make_amount), term=guard("term", make_term))


@value_object
class NeedQuery:
    amount: str
    term: str
    amount_from: str = ""
    term_from: str = ""


def need_query(
    amount: Annotated[str, Query()] = "",
    term: Annotated[str, Query()] = "",
    amount_from: Annotated[str, Query()] = "",
    term_from: Annotated[str, Query()] = "",
) -> NeedQuery:
    return NeedQuery(amount=amount, term=term, amount_from=amount_from, term_from=term_from)


@value_object
class FilterQuery:
    """Фильтры экрана подбора как пришли из адреса; разбирает `parse_offer_filter`."""

    fit: str = ""
    product: str = ""
    max_payment: str = ""
    sort: str = ""
    bank: str = ""
    max_rate: str = ""
    instant: str = ""


def filter_query(  # noqa: PLR0913 — поля фильтров перечисляются в сигнатуре зависимости
    *,
    fit: Annotated[str, Query()] = "",
    product: Annotated[str, Query()] = "",
    max_payment: Annotated[str, Query()] = "",
    sort: Annotated[str, Query()] = "",
    bank: Annotated[str, Query()] = "",
    max_rate: Annotated[str, Query()] = "",
    instant: Annotated[str, Query()] = "",
) -> FilterQuery:
    return FilterQuery(
        fit=fit,
        product=product,
        max_payment=max_payment,
        sort=sort,
        bank=bank,
        max_rate=max_rate,
        instant=instant,
    )


@value_object
class OffersQuery:
    need: NeedQuery
    filters: FilterQuery


def offers_query(
    need: Annotated[NeedQuery, Depends(need_query)],
    filters: Annotated[FilterQuery, Depends(filter_query)],
) -> OffersQuery:
    return OffersQuery(need=need, filters=filters)


INSTANT_ONLY = "1"


def _positive(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw) if raw else None
    except InvalidOperation:
        return None
    return value if value is not None and value.is_finite() and value > 0 else None


def parse_offer_filter(query: FilterQuery, products: tuple[Product, ...]) -> OfferFilter:
    """Непонятное значение фильтра заменяется на «без фильтра», ошибку клиенту не показываем."""
    known = {product.code for product in products}
    try:
        cap = Decimal(query.max_payment) if query.max_payment else None
    except InvalidOperation:
        cap = None
    if cap is not None and (not cap.is_finite() or cap <= 0):
        cap = None
    try:
        sort = OfferSort(query.sort) if query.sort else OfferSort.CATALOG
    except ValueError:
        sort = OfferSort.CATALOG
    banks = {product.bank for product in products}
    return OfferFilter(
        suitable_only=query.fit == SUITABLE_ONLY,
        product_code=query.product if query.product in known else "",
        max_payment=cap,
        sort=sort,
        bank=query.bank if query.bank in banks else "",
        max_rate=_positive(query.max_rate),
        instant_only=query.instant == INSTANT_ONLY,
    )


def _lower(raw: str, upper: Decimal, floor: Decimal) -> Decimal | None:
    """Нижняя граница диапазона: пустая, неверная или равная верхней значит «точное значение»."""
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    value = min(max(value, floor), upper)
    return None if value == upper else value


def parse_need_tolerant(query: NeedQuery, bounds: NeedBounds) -> NeedRequest:
    """Ползунки: неверное или выходящее за границы значение заменяется ближайшим допустимым."""
    default = default_need(bounds)
    try:
        amount = Decimal(query.amount) if query.amount else default.amount.amount
        term = int(query.term) if query.term else default.term.value
    except (InvalidOperation, ValueError):
        return default
    if not amount.is_finite():
        return default
    amount = min(max(amount, bounds.min_amount.amount), bounds.max_amount.amount)
    term = min(max(term, bounds.min_term.value), bounds.max_term.value)
    amount_low = _lower(query.amount_from, amount, bounds.min_amount.amount)
    term_low = _lower(query.term_from, Decimal(term), Decimal(bounds.min_term.value))
    return NeedRequest(
        amount=Money(amount=amount),
        term=TermMonths(value=term),
        amount_min=None if amount_low is None else Money(amount=amount_low),
        term_min=None if term_low is None else TermMonths(value=int(term_low)),
    )


@value_object
class WhatIfQuery:
    need: NeedQuery
    revenue: str
    payments: str
    tax_debt: str


def what_if_query(
    need: Annotated[NeedQuery, Depends(need_query)],
    revenue: Annotated[str, Query()] = "",
    payments: Annotated[str, Query()] = "",
    tax_debt: Annotated[str, Query()] = "",
) -> WhatIfQuery:
    return WhatIfQuery(need=need, revenue=revenue, payments=payments, tax_debt=tax_debt)


MAX_WHAT_IF_RUBLES = Decimal(10) ** 12


def _rubles(raw: str, current: Money) -> Money | None:
    """Целые рубли с пробелами; пусто — текущее значение; непонятное — None."""
    cleaned = raw.replace(" ", "").replace("\u00a0", "").replace("\u202f", "")
    if not cleaned:
        return current
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value > MAX_WHAT_IF_RUBLES:
        return None
    return Money(amount=value.quantize(Decimal(1)))


@value_object
class ParsedWhatIf:
    change: WhatIf
    misread: bool


def parse_what_if(query: WhatIfQuery, current: WhatIf) -> ParsedWhatIf:
    """Значения «что если»: непонятное поле заменяется текущим, и клиенту об этом говорится."""
    revenue = _rubles(query.revenue, current.revenue_12m)
    payments = _rubles(query.payments, current.monthly_payments)
    tax = {"yes": True, "no": False, "": current.tax_debt}.get(query.tax_debt)
    change = WhatIf(
        revenue_12m=revenue or current.revenue_12m,
        monthly_payments=payments or current.monthly_payments,
        tax_debt=current.tax_debt if tax is None else tax,
    )
    return ParsedWhatIf(change=change, misread=None in (revenue, payments, tax))


@value_object
class InstantForm:
    csrf: str
    request_key: str


def instant_form(
    csrf: Annotated[str, Form()] = "",
    request_key: Annotated[str, Form()] = "",
) -> InstantForm:
    return InstantForm(csrf=csrf, request_key=request_key)


@value_object
class SignForm:
    csrf: str
    agree: str


def sign_form(
    csrf: Annotated[str, Form()] = "",
    agree: Annotated[str, Form()] = "",
) -> SignForm:
    return SignForm(csrf=csrf, agree=agree)


@value_object
class DecisionForm:
    csrf: str
    outcome: str
    note: str
    amount: str
    term: str


def decision_form(
    *,
    csrf: Annotated[str, Form()] = "",
    outcome: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
    term: Annotated[str, Form()] = "",
) -> DecisionForm:
    return DecisionForm(csrf=csrf, outcome=outcome, note=note, amount=amount, term=term)


@value_object
class EmailForm:
    csrf: str
    email: str


def email_form(
    csrf: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
) -> EmailForm:
    return EmailForm(csrf=csrf, email=email)


@value_object
class NameForm:
    csrf: str
    last_name: str
    first_name: str
    patronymic: str
    reason: str


def name_form(
    *,
    csrf: Annotated[str, Form()] = "",
    last_name: Annotated[str, Form()] = "",
    first_name: Annotated[str, Form()] = "",
    patronymic: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> NameForm:
    return NameForm(
        csrf=csrf,
        last_name=last_name,
        first_name=first_name,
        patronymic=patronymic,
        reason=reason,
    )


@value_object
class TicketForm:
    csrf: str
    topic: str
    subject: str
    text: str
    file: UploadFile | None


def ticket_form(
    *,
    csrf: Annotated[str, Form()] = "",
    topic: Annotated[str, Form()] = "",
    subject: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> TicketForm:
    return TicketForm(csrf=csrf, topic=topic, subject=subject, text=text, file=file)


@value_object
class MessageForm:
    csrf: str
    text: str
    file: UploadFile | None


def message_form(
    csrf: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> MessageForm:
    return MessageForm(csrf=csrf, text=text, file=file)


@value_object
class StatementForm:
    csrf: str
    file: UploadFile | None


def statement_form(
    csrf: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> StatementForm:
    return StatementForm(csrf=csrf, file=file)


def read_statement(file: UploadFile | None) -> bytes:
    """Байты выписки; больше предела не читаются: разбор сам скажет, что файл велик."""
    if file is None or not file.filename:
        return b""
    return file.file.read(MAX_STATEMENT_BYTES + 1)


def read_upload(file: UploadFile | None) -> Upload | None:
    """Файл из формы; пустое поле значит «без файла». Больше 10 МиБ не читается целиком."""
    if file is None or not file.filename:
        return None
    content = file.file.read(MAX_ATTACHMENT_BYTES + 1)
    if not content:
        return None
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise FieldError("file", "Файл больше 10 МиБ")
    return Upload(filename=file.filename, content=content)


@value_object
class FaultForm:
    csrf: str
    target: str
    mode: str


def fault_form(
    csrf: Annotated[str, Form()] = "",
    target: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "",
) -> FaultForm:
    return FaultForm(csrf=csrf, target=target, mode=mode)


@value_object
class ResetForm:
    csrf: str
    confirm: str


def reset_form(
    csrf: Annotated[str, Form()] = "", confirm: Annotated[str, Form()] = ""
) -> ResetForm:
    return ResetForm(csrf=csrf, confirm=confirm)


@value_object
class PolicyForm:
    csrf: str
    auto_approve_from: str
    auto_reject_below: str
    reject_delinquencies: str
    auto_payment_share: str
    note: str


def policy_form(  # noqa: PLR0913 — поля формы на границе HTTP
    *,
    csrf: Annotated[str, Form()] = "",
    auto_approve_from: Annotated[str, Form()] = "",
    auto_reject_below: Annotated[str, Form()] = "",
    reject_delinquencies: Annotated[str, Form()] = "",
    auto_payment_share: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
) -> PolicyForm:
    return PolicyForm(
        csrf=csrf,
        auto_approve_from=auto_approve_from,
        auto_reject_below=auto_reject_below,
        reject_delinquencies=reject_delinquencies,
        auto_payment_share=auto_payment_share,
        note=note,
    )


def _policy_integer(field: str, raw: str, minimum: int, maximum: int) -> int:
    if not raw.strip().isascii() or not raw.strip().isdecimal():
        raise FieldError(field, "Укажите целое число")
    normalized = raw.strip().lstrip("0") or "0"
    if len(normalized) > len(str(maximum)):
        raise FieldError(field, f"Укажите число от {minimum} до {maximum}")
    value = int(normalized)
    if not minimum <= value <= maximum:
        raise FieldError(field, f"Укажите число от {minimum} до {maximum}")
    return value


def parse_policy(form: PolicyForm) -> PolicyDraft:
    approve = _policy_integer("auto_approve_from", form.auto_approve_from, 1, 100)
    reject = _policy_integer("auto_reject_below", form.auto_reject_below, 0, approve - 1)
    delinquencies = _policy_integer("reject_delinquencies", form.reject_delinquencies, 1, 12)
    share = _parse_policy_share(form.auto_payment_share)
    params = PolicyParams(
        auto_approve_from=approve,
        auto_reject_below=reject,
        reject_delinquencies=delinquencies,
        auto_payment_share=share,
    )
    return guard("note", lambda: PolicyDraft(params=params, note=form.note))


def _parse_policy_share(raw: str) -> Decimal:
    try:
        percent = Decimal(raw.strip().replace(",", "."))
    except DecimalException as error:
        raise FieldError("auto_payment_share", "Укажите долю платежа от 5% до 40%") from error
    if not percent.is_finite() or not MIN_SHARE * 100 <= percent <= MAX_SHARE * 100:
        raise FieldError("auto_payment_share", "Укажите долю платежа от 5% до 40%")
    parts = percent.as_tuple()
    if not isinstance(parts.exponent, int):
        raise FieldError("auto_payment_share", "Укажите конечное число")
    # Сдвиг десятичной точки без округления текущим Decimal-контекстом.
    return Decimal((parts.sign, parts.digits, parts.exponent - 2))
