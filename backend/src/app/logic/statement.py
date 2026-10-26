"""Банковская выписка в формате 1CClientBankExchange (docs/features/bank-statement/spec.md).

Формат сверен с описанием на 1С ИТС (версия 1.02): строки «Ключ=Значение», документы — секции
от «СекцияДокумент=…» до «КонецДокумента». Правила отнесения операций — ключевые слова в
назначении платежа; это рабочие гипотезы прототипа.
"""

import calendar
import random
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Final

from app.domain.base import value_object
from app.domain.money import Money

MAX_STATEMENT_BYTES: Final = 2 * 1024 * 1024
HEADER: Final = "1CClientBankExchange"
YEAR_MONTHS: Final = 12
LOAN_WINDOW_MONTHS: Final = 3
CHART_MONTHS: Final = 12
RUBLE: Final = Decimal(1)
ENCODINGS: Final = {"windows": "cp1251", "dos": "cp866"}

EMPTY_FILE: Final = "Выберите файл выписки"
TOO_LARGE: Final = "Файл больше 2 МиБ: выгрузите выписку за меньший период"
NOT_1C: Final = (
    "Это не выписка в формате 1С: выгрузите выписку из клиент-банка в формате «1С: Предприятие»"
)
NO_OPERATIONS: Final = (
    "В выписке нет операций компании с ИНН {inn}: проверьте, что выгрузили выписку этой компании"
)


class StatementError(Exception):
    """Выписку нельзя разобрать; `message` — что сказать клиенту."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@value_object
class StatementDocument:
    amount: Decimal
    received: date | None
    written_off: date | None
    payer_inn: str
    receiver_inn: str
    receiver_name: str
    purpose: str


@value_object
class Statement:
    start: date | None
    end: date | None
    documents: tuple[StatementDocument, ...]


@value_object
class StatementSummary:
    period_start: date
    period_end: date
    months: int
    revenue_12m: Money | None
    revenue_previous_12m: Money | None
    monthly_loan_payments: Money
    has_loans: bool
    taxes: Money
    monthly_revenue: tuple[tuple[date, Money], ...]
    excluded_count: int
    excluded_amount: Money


def decode_statement(raw: bytes) -> str:
    """Текст выписки: UTF-8, если читается; иначе по полю «Кодировка» (Windows или DOS)."""
    if not raw:
        raise StatementError(EMPTY_FILE)
    if len(raw) > MAX_STATEMENT_BYTES:
        raise StatementError(TOO_LARGE)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode(_declared_encoding(raw), errors="replace")
    text = text.lstrip("﻿ \t\r\n")
    if not text.startswith(HEADER):
        raise StatementError(NOT_1C)
    return text


def _declared_encoding(raw: bytes) -> str:
    """Поле «Кодировка» в обеих кодировках выглядит одинаково только латиницей, поэтому ищем
    его в тексте, прочитанном как cp1251, и как cp866."""
    for guess in ("cp1251", "cp866"):
        for line in raw.decode(guess, errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "Кодировка":
                return ENCODINGS.get(value.strip().casefold(), "cp1251")
    return "cp1251"


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        day, month, year = (int(part) for part in value.strip().split("."))
        return date(year, month, day)
    except ValueError:
        return None


def _amount(value: str | None) -> Decimal:
    if not value:
        return Decimal(0)
    try:
        parsed = Decimal(value.strip().replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return Decimal(0)
    return parsed if parsed.is_finite() and parsed > 0 else Decimal(0)


def _document(fields: dict[str, str]) -> StatementDocument:
    return StatementDocument(
        amount=_amount(fields.get("Сумма")),
        received=_date(fields.get("ДатаПоступило")),
        written_off=_date(fields.get("ДатаСписано")),
        payer_inn=fields.get("ПлательщикИНН", "").strip(),
        receiver_inn=fields.get("ПолучательИНН", "").strip(),
        receiver_name=(fields.get("Получатель") or fields.get("Получатель1") or "").strip(),
        purpose=fields.get("НазначениеПлатежа", "").strip(),
    )


def parse_statement(text: str) -> Statement:
    header: dict[str, str] = {}
    documents: list[StatementDocument] = []
    current: dict[str, str] | None = None
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if key == "СекцияДокумент":
            current = {}
        elif key == "КонецДокумента" and current is not None:
            documents.append(_document(current))
            current = None
        elif sep and current is not None:
            current[key] = value
        elif sep:
            header.setdefault(key, value)
    return Statement(
        start=_date(header.get("ДатаНачала")),
        end=_date(header.get("ДатаКонца")),
        documents=tuple(documents),
    )


def months_before(day: date, months: int) -> date:
    """Тот же день на `months` месяцев раньше; если такого дня нет — последний день месяца."""
    index = day.year * YEAR_MONTHS + day.month - 1 - months
    year, month = divmod(index, YEAR_MONTHS)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


def _has(purpose: str, *words: str) -> bool:
    return any(word in purpose for word in words)


def _excluded_income(document: StatementDocument, inn: str) -> bool:
    purpose = document.purpose.casefold()
    own = document.payer_inn == inn
    loan = _has(purpose, "кредит", "займ") and _has(purpose, "выдач", "предоставл", "зачисл")
    return own or loan or "возврат" in purpose


def _loan_payment(document: StatementDocument) -> bool:
    purpose = document.purpose.casefold()
    return _has(purpose, "кредит", "займ") and _has(purpose, "погаш", "процент", "платеж", "платёж")


def _tax(document: StatementDocument) -> bool:
    name = document.receiver_name.casefold()
    purpose = document.purpose.casefold()
    return _has(name, "уфк", "казначейств") or _has(purpose, "налог", "ндс", "усн", "взнос")


def _total(pairs: list[tuple[date, Decimal]], after: date, until: date) -> Decimal:
    return sum((amount for day, amount in pairs if after < day <= until), Decimal(0))


def _chart(income: list[tuple[date, Decimal]], end: date) -> tuple[tuple[date, Money], ...]:
    firsts = [months_before(end.replace(day=1), back) for back in range(CHART_MONTHS - 1, -1, -1)]
    return tuple(
        (
            first,
            Money(
                amount=sum(
                    (a for day, a in income if (day.year, day.month) == (first.year, first.month)),
                    Decimal(0),
                )
            ),
        )
        for first in firsts
    )


def _period(statement: Statement, dates: list[date]) -> tuple[date, date]:
    start = statement.start or min(dates)
    end = statement.end or max(dates)
    return start, end


def _whole_months(start: date, end: date) -> int:
    """Полных месяцев в периоде с концом включительно: 01.10.2024–30.09.2026 — 24 месяца."""
    after = end + timedelta(days=1)
    months = (after.year - start.year) * YEAR_MONTHS + after.month - start.month
    if after.day < start.day:
        months -= 1
    return max(months, 0)


def summarize(statement: Statement, inn: str) -> StatementSummary:
    """Выручка, платежи по кредитам и налоги компании по выписке."""
    incoming = [d for d in statement.documents if d.received and d.receiver_inn == inn]
    outgoing = [d for d in statement.documents if d.written_off and d.payer_inn == inn]
    dates = [d.received for d in incoming if d.received] + [
        d.written_off for d in outgoing if d.written_off
    ]
    if not dates:
        raise StatementError(NO_OPERATIONS.format(inn=inn))
    start, end = _period(statement, dates)
    revenue = [
        (d.received, d.amount) for d in incoming if d.received and not _excluded_income(d, inn)
    ]
    excluded = [d for d in incoming if _excluded_income(d, inn)]
    loans = [(d.written_off, d.amount) for d in outgoing if d.written_off and _loan_payment(d)]
    year_ago, two_years_ago = months_before(end, YEAR_MONTHS), months_before(end, 2 * YEAR_MONTHS)
    covers_year = start <= year_ago + timedelta(days=1)
    covers_two = start <= two_years_ago + timedelta(days=1)
    loan_total = _total(loans, months_before(end, LOAN_WINDOW_MONTHS), end)
    monthly_loans = (loan_total / LOAN_WINDOW_MONTHS).quantize(RUBLE, rounding=ROUND_HALF_UP)
    return StatementSummary(
        period_start=start,
        period_end=end,
        months=_whole_months(start, end),
        revenue_12m=Money(amount=_total(revenue, year_ago, end)) if covers_year else None,
        revenue_previous_12m=(
            Money(amount=_total(revenue, two_years_ago, year_ago)) if covers_two else None
        ),
        monthly_loan_payments=Money(amount=monthly_loans),
        has_loans=monthly_loans > 0,
        taxes=Money(amount=sum((d.amount for d in outgoing if _tax(d)), Decimal(0))),
        monthly_revenue=_chart(revenue, end),
        excluded_count=len(excluded),
        excluded_amount=Money(amount=sum((d.amount for d in excluded), Decimal(0))),
    )


# --- Пример выписки -----------------------------------------------------------------------------

SAMPLE_MONTHS: Final = 24
SAMPLE_ACCOUNT: Final = "40702810000000000001"
SAMPLE_BUYERS: Final = (
    ("7702000011", "ООО «Ромашка»"),
    ("7703000022", "ООО «Северный ветер»"),
    ("7704000033", "ИП Лебедев А. В."),
    ("7705000044", "ООО «Торговый дом Восток»"),
)
SAMPLE_BANK_INN: Final = "7706000055"
SAMPLE_TREASURY_INN: Final = "7707000066"
SAMPLE_LOAN_MONTH: Final = SAMPLE_MONTHS - 14


type Party = tuple[str, str]


@value_object
class SampleLine:
    """Одна операция примера: кто платит, кто получает, поступление это или списание."""

    day: date
    amount: Decimal
    payer: Party
    receiver: Party
    purpose: str
    incoming: bool


def _sample_document(number: int, line: SampleLine) -> list[str]:
    stamp = line.day.strftime("%d.%m.%Y")
    return [
        "СекцияДокумент=Платежное поручение",
        f"Номер={number}",
        f"Дата={stamp}",
        f"Сумма={line.amount.quantize(Decimal('0.01'))}",
        f"ПлательщикИНН={line.payer[0]}",
        f"Плательщик={line.payer[1]}",
        f"ПолучательИНН={line.receiver[0]}",
        f"Получатель={line.receiver[1]}",
        f"ДатаПоступило={stamp}" if line.incoming else f"ДатаСписано={stamp}",
        f"НазначениеПлатежа={line.purpose}",
        "КонецДокумента",
    ]


def _sample_month(rng: random.Random, inn: str, month: int, first: date) -> list[SampleLine]:
    company: Party = (inn, "Компания")
    bank: Party = (SAMPLE_BANK_INN, "ПАО «Банк»")
    total = Decimal(900_000 + 30_000 * month) * Decimal(rng.randint(94, 106)) / 100
    weights = [rng.randint(2, 6) for _ in range(rng.randint(3, 5))]
    lines = [
        SampleLine(
            day=first + timedelta(days=rng.randint(0, 27)),
            amount=(total * weight / sum(weights)).quantize(Decimal("0.01")),
            payer=SAMPLE_BUYERS[rng.randrange(len(SAMPLE_BUYERS))],
            receiver=company,
            purpose=f"Оплата по договору поставки № {rng.randint(10, 99)}, в т.ч. НДС",
            incoming=True,
        )
        for weight in weights
    ]
    lines.append(
        SampleLine(
            day=first + timedelta(days=14),
            amount=Decimal(150_000),
            payer=company,
            receiver=company,
            purpose="Перевод собственных средств между своими счетами",
            incoming=True,
        )
    )
    if month == SAMPLE_LOAN_MONTH:
        lines.append(
            SampleLine(
                day=first + timedelta(days=3),
                amount=Decimal(1_200_000),
                payer=bank,
                receiver=company,
                purpose="Выдача кредита по кредитному договору № 77",
                incoming=True,
            )
        )
    if month > SAMPLE_LOAN_MONTH:
        lines.append(
            SampleLine(
                day=first + timedelta(days=20),
                amount=Decimal(58_000),
                payer=company,
                receiver=bank,
                purpose="Погашение кредита и процентов по договору № 77",
                incoming=False,
            )
        )
    if first.month % 3 == 1:
        lines.append(
            SampleLine(
                day=first + timedelta(days=24),
                amount=Decimal(rng.randint(60, 90) * 1000),
                payer=company,
                receiver=(SAMPLE_TREASURY_INN, "УФК по г. Москве (ИФНС № 1)"),
                purpose="Налог по упрощённой системе налогообложения за квартал",
                incoming=False,
            )
        )
    return lines


def sample_statement(inn: str, today: date) -> bytes:
    """Синтетическая выписка за 24 месяца для показа: рост выручки, свои переводы, кредит,
    его погашение и налоги. Одинакова для одной компании в один день."""
    rng = random.Random(f"{inn}:{today.isoformat()}")  # noqa: S311 — синтетические данные
    start = months_before(today, SAMPLE_MONTHS) + timedelta(days=1)
    operations = [
        line
        for month in range(SAMPLE_MONTHS)
        for line in _sample_month(
            rng, inn, month, months_before(today.replace(day=1), SAMPLE_MONTHS - 1 - month)
        )
        if start <= line.day <= today
    ]
    stamp_start, stamp_end = start.strftime("%d.%m.%Y"), today.strftime("%d.%m.%Y")
    header = [
        HEADER,
        "ВерсияФормата=1.02",
        "Кодировка=UTF-8",
        "Отправитель=Гамма кредитование · Бизнес (пример)",
        f"ДатаСоздания={stamp_end}",
        f"ДатаНачала={stamp_start}",
        f"ДатаКонца={stamp_end}",
        f"РасчСчет={SAMPLE_ACCOUNT}",
        "СекцияРасчСчет",
        f"ДатаНачала={stamp_start}",
        f"ДатаКонца={stamp_end}",
        f"РасчСчет={SAMPLE_ACCOUNT}",
        "КонецРасчСчет",
    ]
    body = [
        text for number, line in enumerate(operations, 1) for text in _sample_document(number, line)
    ]
    return "\r\n".join([*header, *body, "КонецФайла", ""]).encode("utf-8")
