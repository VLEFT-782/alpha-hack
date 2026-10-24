"""Анкета из банковской выписки (bank-statement): разбор, расчёт, подстановка в форму.

Требования: REQ-FUN-011 (обогащение из источника), REQ-FUN-010 (уточнение данных),
REQ-FUN-007 (данные не вводятся повторно), REQ-FUN-004 (понятный показ), REQ-CON-002
(только синтетические данные). Все выписки собираются здесь же строками.
"""

import re
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from browser import Browser
from httpx import Response
from test_web import finished_path, signed_in
from world import LLC_INN, World

from app.domain.facts import FactCode
from app.domain.identity import with_checksum
from app.domain.money import Money
from app.logic.formatting import format_money
from app.logic.statement import (
    MAX_STATEMENT_BYTES,
    Statement,
    StatementDocument,
    StatementError,
    StatementSummary,
    decode_statement,
    parse_statement,
    sample_statement,
    summarize,
)

COMPANY_INN = LLC_INN.value
COMPANY_NAME = 'ООО "Ромашка"'
BUYER_INN = with_checksum("165500001")
BUYER_NAME = 'ООО "Покупатель"'
SUPPLIER_INN = with_checksum("165500002")
SUPPLIER_NAME = 'ООО "Поставщик"'
BANK_INN = with_checksum("770200003")
BANK_NAME = 'АО "Синтетический банк"'
OTHER_INN = with_checksum("165500004")
TREASURY_INN = with_checksum("770300005")

SALE = "Оплата по договору поставки № 5 без НДС"
OWN_TRANSFER = "Перевод собственных средств между своими счетами"
LOAN_ISSUE = "Выдача кредита по кредитному договору № 12-К"
REFUND = "Возврат излишне перечисленной оплаты по счету № 44"
LOAN_PRINCIPAL = "Погашение основного долга по кредитному договору № 12-К"
LOAN_INTEREST = "Уплата процентов по кредиту по договору № 12-К"
SUPPLIER_PAYMENT = "Оплата по счету № 77 за сырье"

FULL_START = date(2024, 10, 1)
FULL_END = date(2026, 9, 30)
LAST_YEAR = [
    *(date(2025, month, 15) for month in range(10, 13)),
    *(date(2026, month, 15) for month in range(1, 10)),
]
PREVIOUS_YEAR = [
    *(date(2024, month, 15) for month in range(10, 13)),
    *(date(2025, month, 15) for month in range(1, 10)),
]

MSG_EMPTY = "Выберите файл выписки"
MSG_TOO_BIG = "Файл больше 2 МиБ: выгрузите выписку за меньший период"
MSG_NOT_1C = "Это не выписка в формате 1С"
MSG_SHORT = "для выручки за год нужна выписка хотя бы за 12 месяцев"

INPUT_TAG = re.compile(r"<input\b[^>]*>")
VALUE_ATTR = re.compile(r'\bvalue="([^"]*)"')
TAG = re.compile(r"<[^>]+>")


# --- сборка синтетических выписок ------------------------------------------


def day_text(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def document(  # noqa: PLR0913 — поля документа выписки перечислены явно
    *,
    amount: str,
    payer_inn: str,
    receiver_inn: str,
    receiver_name: str,
    purpose: str,
    received: date | None = None,
    written_off: date | None = None,
    receiver_key: str = "Получатель1",
) -> list[str]:
    stamp = received or written_off
    assert stamp is not None
    lines = [
        "СекцияДокумент=Платежное поручение",
        "Номер=1",
        f"Дата={day_text(stamp)}",
        f"Сумма={amount}",
        f"ПлательщикСчет=40702810000000000{payer_inn[-3:]}",
        f"ПлательщикИНН={payer_inn}",
        "Плательщик1=Синтетический плательщик",
        f"ПолучательСчет=40702810000000000{receiver_inn[-3:]}",
        f"ПолучательИНН={receiver_inn}",
        f"{receiver_key}={receiver_name}",
    ]
    if written_off is not None:
        lines.append(f"ДатаСписано={day_text(written_off)}")
    if received is not None:
        lines.append(f"ДатаПоступило={day_text(received)}")
    lines += [f"НазначениеПлатежа={purpose}", "КонецДокумента"]
    return lines


def income(day: date, amount: str, purpose: str = SALE, payer: str = BUYER_INN) -> list[str]:
    return document(
        amount=amount,
        payer_inn=payer,
        receiver_inn=COMPANY_INN,
        receiver_name=COMPANY_NAME,
        purpose=purpose,
        received=day,
    )


def payment(
    day: date,
    amount: str,
    purpose: str,
    receiver_inn: str = SUPPLIER_INN,
    receiver_name: str = SUPPLIER_NAME,
) -> list[str]:
    return document(
        amount=amount,
        payer_inn=COMPANY_INN,
        receiver_inn=receiver_inn,
        receiver_name=receiver_name,
        purpose=purpose,
        written_off=day,
    )


def statement_text(
    documents: list[list[str]],
    start: date | None,
    end: date | None,
    encoding: str | None = "Windows",
) -> str:
    header = ["1CClientBankExchange", "ВерсияФормата=1.02"]
    if encoding is not None:
        header.append(f"Кодировка={encoding}")
    header += ["Отправитель=Синтетический клиент-банк", "Получатель=Бухгалтерский учет"]
    if start is not None and end is not None:
        header += [f"ДатаНачала={day_text(start)}", f"ДатаКонца={day_text(end)}"]
    header += [
        "РасчСчет=40702810000000000001",
        "СекцияРасчСчет",
        "РасчСчет=40702810000000000001",
        "НачальныйОстаток=0.00",
        "КонецРасчСчет",
    ]
    body = [line for lines in documents for line in lines]
    return "\r\n".join([*header, *body, "КонецФайла", ""])


def revenue_documents(days: list[date], amount: str) -> list[list[str]]:
    return [income(day, amount) for day in days]


def loan_documents(days: list[date]) -> list[list[str]]:
    result: list[list[str]] = []
    for day in days:
        result.append(payment(day, "25000.00", LOAN_PRINCIPAL, BANK_INN, BANK_NAME))
        result.append(payment(day, "5000.00", LOAN_INTEREST, BANK_INN, BANK_NAME))
    return result


def full_documents(*, loans: bool = True) -> list[list[str]]:
    """24 месяца: выручка 800 000 в месяц за предыдущий год, 1 000 000 за последний.

    Исключения: свой перевод 500 000, кредит 3 000 000, возврат 70 000 (всего 3 570 000).
    Кредитные списания 30 000 в июле, августе, сентябре 2026 и одно раньше окна (июнь).
    Налоги 40 000 + 15 000, оплата поставщику 200 000, чужая операция без компании.
    """
    documents = [
        *revenue_documents(PREVIOUS_YEAR, "800000.00"),
        *revenue_documents(LAST_YEAR, "1000000.00"),
        income(date(2026, 3, 10), "500000.00", OWN_TRANSFER, COMPANY_INN),
        income(date(2025, 11, 5), "3000000.00", LOAN_ISSUE, BANK_INN),
        income(date(2026, 4, 20), "70000.00", REFUND, SUPPLIER_INN),
        payment(
            date(2026, 7, 28),
            "40000.00",
            "Авансовый платеж по УСН за 2 квартал 2026 года",
            TREASURY_INN,
            "УФК по г. Москве (ИФНС России № 8 по г. Москве)",
        ),
        payment(
            date(2026, 8, 14),
            "15000.00",
            "Страховые взносы на ОПС за июль 2026 года",
            TREASURY_INN,
            "Казначейство России (ФНС России)",
        ),
        payment(date(2026, 8, 5), "200000.00", SUPPLIER_PAYMENT),
        document(
            amount="999999.00",
            payer_inn=OTHER_INN,
            receiver_inn=BUYER_INN,
            receiver_name=BUYER_NAME,
            purpose=SALE,
            received=date(2026, 5, 5),
        ),
    ]
    if loans:
        documents += loan_documents([date(2026, 7, 25), date(2026, 8, 25), date(2026, 9, 25)])
        documents.append(
            payment(date(2026, 6, 25), "25000.00", LOAN_PRINCIPAL, BANK_INN, BANK_NAME)
        )
    return documents


def full_text(encoding: str | None = "Windows") -> str:
    return statement_text(full_documents(), FULL_START, FULL_END, encoding)


def short_text() -> str:
    """Шесть месяцев (01.05–31.10.2026): выручка 1 000 000 в месяц, кредит 30 000 в месяц."""
    days = [date(2026, month, 15) for month in range(5, 11)]
    documents = [
        *revenue_documents(days, "1000000.00"),
        *loan_documents([date(2026, 8, 25), date(2026, 9, 25), date(2026, 10, 25)]),
    ]
    return statement_text(documents, date(2026, 5, 1), date(2026, 10, 31))


def summary_of(text: str, inn: str = COMPANY_INN) -> StatementSummary:
    return summarize(parse_statement(text), inn)


def rubles(amount: int | str) -> Money:
    return Money(amount=Decimal(amount))


# --- раскодирование и ошибки файла (REQ-FUN-011) ----------------------------


@pytest.mark.parametrize(
    ("codec", "encoding_field"),
    [("cp1251", "Windows"), ("cp866", "DOS"), ("utf-8", "Windows"), ("cp1251", None)],
)
def test_req_fun_011_statement_in_any_supported_encoding_reads_the_same(
    codec: str, encoding_field: str | None
) -> None:
    text = full_text(encoding_field)
    raw = text.encode(codec)

    parsed = parse_statement(decode_statement(raw))

    assert parsed == parse_statement(text)
    assert any(doc.purpose == LOAN_PRINCIPAL for doc in parsed.documents)


@pytest.mark.parametrize("codec", ["cp1251", "cp866", "utf-8"])
def test_req_fun_011_encodings_give_the_same_summary(codec: str) -> None:
    encoding_field = "DOS" if codec == "cp866" else "Windows"
    raw = full_text(encoding_field).encode(codec)

    summary = summarize(parse_statement(decode_statement(raw)), COMPANY_INN)

    assert summary.revenue_12m == rubles(12_000_000)
    assert summary.revenue_previous_12m == rubles(9_600_000)


def test_req_fun_011_utf8_bom_and_leading_spaces_are_allowed() -> None:
    text = full_text()
    raw = ("\ufeff  " + text).encode("utf-8")

    parsed = parse_statement(decode_statement(raw))

    assert parsed == parse_statement(text)
    assert len(parsed.documents) == len(full_documents())


def test_req_fun_011_empty_file_asks_to_choose_a_file() -> None:
    with pytest.raises(StatementError) as raised:
        decode_statement(b"")
    assert raised.value.message == MSG_EMPTY


def test_req_fun_011_file_over_two_mebibytes_is_refused() -> None:
    head = full_text().encode("cp1251")
    raw = head + b" " * (MAX_STATEMENT_BYTES + 1 - len(head))
    assert len(raw) == MAX_STATEMENT_BYTES + 1

    with pytest.raises(StatementError) as raised:
        decode_statement(raw)

    assert raised.value.message == MSG_TOO_BIG


def test_req_fun_011_file_of_exactly_two_mebibytes_is_accepted() -> None:
    assert MAX_STATEMENT_BYTES == 2 * 1024 * 1024
    head = full_text().encode("cp1251")
    raw = head + b"\r\n" * ((MAX_STATEMENT_BYTES - len(head)) // 2)
    raw += b" " * (MAX_STATEMENT_BYTES - len(raw))
    assert len(raw) == MAX_STATEMENT_BYTES

    text = decode_statement(raw)

    assert text.lstrip("\ufeff ").startswith("1CClientBankExchange")


@pytest.mark.parametrize(
    "raw",
    [
        "Дата;Сумма;Назначение\r\n01.09.2026;1000;Оплата\r\n".encode("cp1251"),
        b"%PDF-1.7 synthetic",
        "<html><body>Выписка</body></html>".encode(),
        ("Выписка\r\n" + full_text()).encode("cp1251"),
    ],
)
def test_req_fun_011_file_not_in_1c_format_is_refused(raw: bytes) -> None:
    with pytest.raises(StatementError) as raised:
        decode_statement(raw)
    assert raised.value.message.startswith(MSG_NOT_1C)


# --- разбор документов (REQ-FUN-011) ----------------------------------------


def test_req_fun_011_document_fields_are_taken_from_the_section() -> None:
    text = statement_text([income(date(2026, 9, 15), "1500.50")], FULL_START, FULL_END)

    parsed = parse_statement(text)

    assert parsed == Statement(
        start=FULL_START,
        end=FULL_END,
        documents=(
            StatementDocument(
                amount=Decimal("1500.50"),
                received=date(2026, 9, 15),
                written_off=None,
                payer_inn=BUYER_INN,
                receiver_inn=COMPANY_INN,
                receiver_name=COMPANY_NAME,
                purpose=SALE,
            ),
        ),
    )


def test_req_fun_011_written_off_date_is_read() -> None:
    text = statement_text([payment(date(2026, 8, 5), "200000.00", SUPPLIER_PAYMENT)], None, None)

    (only,) = parse_statement(text).documents

    assert only.written_off == date(2026, 8, 5)
    assert only.received is None
    assert only.payer_inn == COMPANY_INN


def test_req_fun_011_amount_with_comma_reads_like_with_dot() -> None:
    with_dot = statement_text([income(date(2026, 9, 15), "1500.50")], FULL_START, FULL_END)
    with_comma = statement_text([income(date(2026, 9, 15), "1500,50")], FULL_START, FULL_END)

    assert parse_statement(with_comma) == parse_statement(with_dot)
    assert parse_statement(with_comma).documents[0].amount == Decimal("1500.50")


def test_req_fun_011_whole_statement_with_commas_gives_the_same_summary() -> None:
    with_comma = full_text().replace(".00\r\n", ",00\r\n")
    assert ",00\r\n" in with_comma

    assert summary_of(with_comma) == summary_of(full_text())
    assert summary_of(with_comma).revenue_12m == rubles(12_000_000)


@pytest.mark.parametrize("key", ["Получатель", "Получатель1"])
def test_req_fun_011_receiver_name_from_either_field(key: str) -> None:
    lines = document(
        amount="10.00",
        payer_inn=COMPANY_INN,
        receiver_inn=TREASURY_INN,
        receiver_name="УФК по г. Москве",
        purpose="Налог",
        written_off=date(2026, 9, 1),
        receiver_key=key,
    )

    (only,) = parse_statement(statement_text([lines], None, None)).documents

    assert only.receiver_name == "УФК по г. Москве"


def test_req_fun_011_statement_without_header_dates_has_no_period() -> None:
    text = statement_text([income(date(2026, 9, 15), "10.00")], None, None)

    parsed = parse_statement(text)

    assert parsed.start is None
    assert parsed.end is None
    assert len(parsed.documents) == 1


def test_req_fun_011_all_document_sections_are_read() -> None:
    parsed = parse_statement(full_text())

    assert len(parsed.documents) == len(full_documents())


# --- расчёт: выручка (REQ-FUN-011) ------------------------------------------


def test_req_fun_011_24_month_statement_fills_both_revenues_without_exclusions() -> None:
    summary = summary_of(full_text())

    assert summary.period_start == FULL_START
    assert summary.period_end == FULL_END
    assert summary.months == 24
    assert summary.revenue_12m == rubles(12_000_000)
    assert summary.revenue_previous_12m == rubles(9_600_000)


def test_req_fun_011_excluded_receipts_are_counted() -> None:
    summary = summary_of(full_text())

    assert summary.excluded_count == 3
    assert summary.excluded_amount == rubles(3_570_000)


@pytest.mark.parametrize(
    ("purpose", "payer"),
    [
        (OWN_TRANSFER, COMPANY_INN),
        ("Оплата по договору поставки № 9", COMPANY_INN),
        (LOAN_ISSUE, BANK_INN),
        ("Предоставление займа по договору № 3", OTHER_INN),
        ("Зачисление кредита на расчетный счет", BANK_INN),
        (REFUND, SUPPLIER_INN),
        ("ВОЗВРАТ денежных средств по претензии", BUYER_INN),
    ],
)
def test_req_fun_011_receipt_not_revenue_is_excluded(purpose: str, payer: str) -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        income(date(2026, 6, 3), "777.00", purpose, payer),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.revenue_12m == rubles(12_000)
    assert summary.excluded_count == 1
    assert summary.excluded_amount == rubles(777)


def test_req_fun_011_ordinary_receipt_mentioning_credit_is_revenue() -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        income(date(2026, 6, 3), "500.00", "Оплата по счету № 8, кредитный лимит покупателя"),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.revenue_12m == rubles(12_500)
    assert summary.excluded_count == 0


def test_req_fun_011_operations_of_other_companies_are_ignored() -> None:
    summary = summary_of(full_text())

    assert summary.revenue_12m == rubles(12_000_000)
    assert summary.taxes == rubles(55_000)


def test_req_fun_011_revenue_windows_split_at_the_same_day_twelve_months_back() -> None:
    documents = [
        income(date(2024, 10, 1), "10.00"),
        income(date(2025, 9, 30), "100.00"),
        income(date(2025, 10, 1), "1.00"),
        income(date(2026, 9, 30), "1000.00"),
    ]
    text = statement_text(documents, FULL_START, FULL_END)

    summary = summary_of(text)

    assert summary.revenue_12m == rubles(1001)
    assert summary.revenue_previous_12m == rubles(110)


def test_req_fun_011_twelve_months_back_from_leap_day_is_end_of_february() -> None:
    documents = [income(date(2027, 2, 28), "100.00"), income(date(2027, 3, 1), "1.00")]
    text = statement_text(documents, date(2026, 3, 1), date(2028, 2, 29))

    summary = summary_of(text)

    assert summary.revenue_12m == rubles(1)
    assert summary.revenue_previous_12m == rubles(100)


@pytest.mark.parametrize(
    ("start", "filled"),
    [
        (date(2024, 10, 1), (True, True)),
        (date(2024, 10, 2), (True, False)),
        (date(2025, 10, 1), (True, False)),
        (date(2025, 10, 2), (False, False)),
    ],
)
def test_req_fun_011_revenue_needs_the_statement_to_cover_the_whole_window(
    start: date, filled: tuple[bool, bool]
) -> None:
    documents = revenue_documents(LAST_YEAR, "1000.00")
    text = statement_text(documents, start, FULL_END)

    summary = summary_of(text)

    found = (summary.revenue_12m is not None, summary.revenue_previous_12m is not None)
    assert found == filled


def test_req_fun_011_short_statement_has_no_yearly_revenue_but_counts_the_rest() -> None:
    summary = summary_of(short_text())

    assert summary.revenue_12m is None
    assert summary.revenue_previous_12m is None
    assert summary.months < 12
    assert summary.has_loans is True
    assert summary.monthly_loan_payments == rubles(30_000)


def test_req_fun_011_period_falls_back_to_document_dates() -> None:
    documents = [income(date(2026, 3, 15), "10.00"), income(date(2026, 9, 20), "10.00")]
    text = statement_text(documents, None, None)

    summary = summary_of(text)

    assert summary.period_start == date(2026, 3, 15)
    assert summary.period_end == date(2026, 9, 20)


# --- расчёт: кредиты и налоги (REQ-FUN-011) ---------------------------------


def test_req_fun_011_loan_payments_are_the_average_of_the_last_three_months() -> None:
    summary = summary_of(full_text())

    assert summary.has_loans is True
    assert summary.monthly_loan_payments == rubles(30_000)


def test_req_fun_011_without_loan_write_offs_there_are_no_loans() -> None:
    text = statement_text(full_documents(loans=False), FULL_START, FULL_END)

    summary = summary_of(text)

    assert summary.has_loans is False
    assert summary.monthly_loan_payments == rubles(0)
    assert summary.revenue_12m == rubles(12_000_000)


@pytest.mark.parametrize(
    "purpose",
    [
        LOAN_PRINCIPAL,
        LOAN_INTEREST,
        "Платеж по договору займа № 4",
        "Платёж по кредиту за сентябрь",
        "Погашение займа по договору № 7",
    ],
)
def test_req_fun_011_loan_write_off_is_recognised(purpose: str) -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        payment(date(2026, 9, 1), "300.00", purpose, BANK_INN, BANK_NAME),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.has_loans is True
    assert summary.monthly_loan_payments == rubles(100)


@pytest.mark.parametrize(
    "purpose",
    [SUPPLIER_PAYMENT, "Погашение задолженности по счету № 3", "Комиссия за ведение счета"],
)
def test_req_fun_011_other_write_offs_are_not_loans(purpose: str) -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        payment(date(2026, 9, 1), "300.00", purpose),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.has_loans is False
    assert summary.monthly_loan_payments == rubles(0)
    assert summary.revenue_12m == rubles(12_000)


def test_req_fun_011_loan_payment_of_another_payer_is_not_counted() -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        document(
            amount="300.00",
            payer_inn=OTHER_INN,
            receiver_inn=BANK_INN,
            receiver_name=BANK_NAME,
            purpose=LOAN_PRINCIPAL,
            written_off=date(2026, 9, 1),
        ),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.has_loans is False
    assert summary.revenue_12m == rubles(12_000)


@pytest.mark.parametrize(
    ("amounts", "expected"),
    [
        (["10000,50", "10000,50", "10000,50"], 10_001),
        (["10000.00", "10000.00", "10000.01"], 10_000),
        (["10000", "10000", "10002"], 10_001),
    ],
)
def test_req_fun_011_monthly_loan_payment_is_rounded_half_up_to_rubles(
    amounts: list[str], expected: int
) -> None:
    days = [date(2026, 7, 25), date(2026, 8, 25), date(2026, 9, 25)]
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        *(
            payment(day, amount, LOAN_PRINCIPAL, BANK_INN, BANK_NAME)
            for day, amount in zip(days, amounts, strict=True)
        ),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.monthly_loan_payments == rubles(expected)


def test_req_fun_011_three_months_back_from_the_31st_is_end_of_february() -> None:
    documents = [
        payment(date(2026, 2, 28), "300000.00", LOAN_PRINCIPAL, BANK_INN, BANK_NAME),
        payment(date(2026, 3, 1), "3000.00", LOAN_PRINCIPAL, BANK_INN, BANK_NAME),
        income(date(2026, 4, 1), "10.00"),
    ]
    text = statement_text(documents, date(2025, 6, 1), date(2026, 5, 31))

    summary = summary_of(text)

    assert summary.monthly_loan_payments == rubles(1000)


def test_req_fun_011_taxes_are_shown_but_not_mixed_into_loans_or_revenue() -> None:
    summary = summary_of(full_text())

    assert summary.taxes == rubles(55_000)
    assert summary.monthly_loan_payments == rubles(30_000)


@pytest.mark.parametrize(
    ("receiver_name", "purpose"),
    [
        ("УФК по Республике Татарстан", "Оплата по требованию"),
        ("Казначейство России (ФНС России)", "Единый налоговый платеж"),
        (SUPPLIER_NAME, "Налог на доходы физических лиц за сентябрь"),
        (SUPPLIER_NAME, "НДС за 3 квартал"),
        (SUPPLIER_NAME, "Налог по УСН за 9 месяцев"),
        (SUPPLIER_NAME, "Страховые взносы за сентябрь"),
    ],
)
def test_req_fun_011_tax_write_off_is_recognised(receiver_name: str, purpose: str) -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        payment(date(2026, 9, 1), "123.00", purpose, TREASURY_INN, receiver_name),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    summary = summary_of(text)

    assert summary.taxes == rubles(123)


def test_req_fun_011_supplier_payment_is_not_a_tax() -> None:
    documents = [
        *revenue_documents(LAST_YEAR, "1000.00"),
        payment(date(2026, 9, 1), "123.00", SUPPLIER_PAYMENT),
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    assert summary_of(text).taxes == rubles(0)
    assert summary_of(text).revenue_12m == rubles(12_000)


def test_req_fun_011_statement_without_company_operations_names_the_inn() -> None:
    documents = [
        document(
            amount="1000.00",
            payer_inn=OTHER_INN,
            receiver_inn=BUYER_INN,
            receiver_name=BUYER_NAME,
            purpose=SALE,
            received=date(2026, 9, 1),
        )
    ]
    text = statement_text(documents, date(2025, 10, 1), FULL_END)

    with pytest.raises(StatementError) as raised:
        summary_of(text)

    assert COMPANY_INN in raised.value.message
    assert raised.value.message.startswith("В выписке нет операций компании с ИНН")


# --- помесячный ряд (REQ-FUN-004) -------------------------------------------


def test_req_fun_004_monthly_revenue_covers_twelve_months_ending_with_the_period() -> None:
    summary = summary_of(full_text())

    months = [month for month, _ in summary.monthly_revenue]
    assert len(months) == 12
    assert months[0] == date(2025, 10, 1)
    assert months[-1] == date(2026, 9, 1)
    assert all(amount == rubles(1_000_000) for _, amount in summary.monthly_revenue)


def test_req_fun_004_months_without_revenue_show_zero() -> None:
    summary = summary_of(short_text())

    months = [month for month, _ in summary.monthly_revenue]
    amounts = [amount for _, amount in summary.monthly_revenue]
    assert months[0] == date(2025, 11, 1)
    assert months[-1] == date(2026, 10, 1)
    assert amounts[:6] == [rubles(0)] * 6
    assert amounts[6:] == [rubles(1_000_000)] * 6


# --- пример выписки (REQ-CON-002) -------------------------------------------

SAMPLE_DAY = date(2026, 10, 21)


def test_req_con_002_sample_is_a_1c_file_in_windows_1251_with_the_company_inn() -> None:
    raw = sample_statement(COMPANY_INN, SAMPLE_DAY)

    assert raw.startswith(b"1CClientBankExchange")
    text = raw.decode("cp1251")
    assert "Кодировка=Windows" in text
    assert COMPANY_INN in text
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")


def test_req_con_002_sample_parses_into_revenue_and_loans() -> None:
    raw = sample_statement(COMPANY_INN, SAMPLE_DAY)

    summary = summarize(parse_statement(decode_statement(raw)), COMPANY_INN)

    assert summary.revenue_12m is not None
    assert summary.revenue_12m.amount > 0
    assert summary.revenue_previous_12m is not None
    assert summary.has_loans is True
    assert summary.monthly_loan_payments.amount > 0
    assert summary.taxes.amount > 0
    assert summary.excluded_count > 0
    assert summary.period_end <= SAMPLE_DAY
    assert (SAMPLE_DAY - summary.period_end).days <= 31


def test_req_con_002_sample_is_the_same_for_the_same_company_and_day() -> None:
    assert sample_statement(COMPANY_INN, SAMPLE_DAY) == sample_statement(COMPANY_INN, SAMPLE_DAY)


def test_req_con_002_sample_belongs_to_the_requested_company() -> None:
    other = sample_statement(OTHER_INN, SAMPLE_DAY)

    summary = summarize(parse_statement(decode_statement(other)), OTHER_INN)

    assert summary.revenue_12m is not None
    assert summary.revenue_12m.amount > 0
    assert COMPANY_INN not in other.decode("cp1251")


# --- веб: загрузка и подстановка в форму (REQ-FUN-010, REQ-FUN-007) ---------


def field_value(html: str, field_id: str) -> str:
    for tag in INPUT_TAG.findall(html):
        if f'id="{field_id}"' in tag:
            found = VALUE_ATTR.search(tag)
            return found.group(1) if found else ""
    raise AssertionError(f"на странице нет поля {field_id}")


def checked_values(html: str, name: str) -> list[str]:
    result: list[str] = []
    for tag in INPUT_TAG.findall(html):
        if f'name="{name}"' in tag and re.search(r"\bchecked\b", tag):
            found = VALUE_ATTR.search(tag)
            assert found is not None
            result.append(found.group(1))
    return result


def plain(html: str) -> str:
    return re.sub(r"\s+", " ", TAG.sub(" ", html).replace("\u00a0", " "))


def upload(browser: Browser, company: UUID, raw: bytes | None) -> Response:
    page = f"/companies/{company}"
    files = None if raw is None else {"file": ("выписка.txt", raw, "text/plain")}
    response: Response = browser.client.post(
        f"{page}/statement", data={"csrf": browser.csrf(page)}, files=files
    )
    return response


def full_raw() -> bytes:
    return full_text().encode("cp1251")


def test_req_fun_010_uploaded_statement_fills_the_finance_form() -> None:
    world = World()
    browser, company = finished_path(world)

    response = upload(browser, company, full_raw())

    assert response.status_code == 200, response.text
    html = response.text
    assert field_value(html, "revenue_12m") == "12000000"
    assert field_value(html, "revenue_previous_12m") == "9600000"
    assert checked_values(html, "has_loans") == ["yes"]
    assert field_value(html, "monthly_payments") == "30000"
    assert "По выписке" in html


def test_req_fun_010_statement_without_loans_marks_no_loans() -> None:
    world = World()
    browser, company = finished_path(world)
    raw = statement_text(full_documents(loans=False), FULL_START, FULL_END).encode("cp1251")

    response = upload(browser, company, raw)

    assert response.status_code == 200, response.text
    assert checked_values(response.text, "has_loans") == ["no"]
    assert field_value(response.text, "revenue_12m") == "12000000"


def test_req_fun_010_short_statement_does_not_fill_yearly_revenue() -> None:
    world = World()
    browser, company = finished_path(world)

    response = upload(browser, company, short_text().encode("cp1251"))

    assert response.status_code == 200, response.text
    html = plain(response.text)
    assert re.search(r"Выписка за \d+ мес\.", html)
    assert MSG_SHORT in html
    assert field_value(response.text, "revenue_12m") != "6000000"
    assert field_value(response.text, "monthly_payments") == "30000"


@pytest.mark.parametrize("codec", ["cp866", "utf-8"])
def test_req_fun_010_upload_in_other_encodings_fills_the_same(codec: str) -> None:
    world = World()
    browser, company = finished_path(world)
    raw = full_text("DOS" if codec == "cp866" else "Windows").encode(codec)

    response = upload(browser, company, raw)

    assert response.status_code == 200, response.text
    assert field_value(response.text, "revenue_12m") == "12000000"


def test_req_fun_004_statement_block_has_chart_and_excluded_line() -> None:
    world = World()
    browser, company = finished_path(world)

    response = upload(browser, company, full_raw())

    assert response.status_code == 200, response.text
    assert len(re.findall(r"\bdata-month=", response.text)) == 12
    html = plain(response.text)
    amount = format_money(rubles(3_570_000)).replace("\u00a0", " ")
    excluded = re.search(r"Не учли как выручку: 3 операц\w* на сумму ([^:]+?): ", html)
    assert excluded is not None, html
    assert excluded.group(1).strip() == amount
    assert "Проверьте цифры и нажмите" in html


def test_req_fun_007_upload_does_not_change_company_facts() -> None:
    world = World()
    browser, company = finished_path(world)
    before = list(world.tables.facts)

    response = upload(browser, company, full_raw())

    assert response.status_code == 200, response.text
    assert field_value(response.text, "revenue_12m") == "12000000"
    assert world.tables.facts == before
    again = browser.client.get(f"/companies/{company}").text
    assert field_value(again, "revenue_12m") == "24000000"


def test_req_fun_007_save_after_upload_goes_the_usual_finance_path() -> None:
    world = World()
    browser, company = finished_path(world)
    page = f"/companies/{company}"
    html = upload(browser, company, full_raw()).text
    world.clock.advance(timedelta(minutes=5))  # клиент проверяет цифры и нажимает «Сохранить»

    saved = browser.post(
        f"{page}/finance",
        page,
        revenue_12m=field_value(html, "revenue_12m"),
        revenue_previous_12m=field_value(html, "revenue_previous_12m"),
        has_tax_debt="no",
        has_loans=checked_values(html, "has_loans")[0],
        monthly_payments=field_value(html, "monthly_payments"),
        debt_balance="400000",
    )

    assert saved.status_code == 303, saved.text
    revenue = [f for f in world.tables.facts if f.code is FactCode.REVENUE_12M]
    assert Decimal(str(revenue[-1].value)) == Decimal(12_000_000)
    after = browser.client.get(page).text
    assert field_value(after, "revenue_12m") == "12000000"
    assert field_value(after, "revenue_previous_12m") == "9600000"


def test_req_fun_007_statement_file_is_not_kept() -> None:
    world = World()
    browser, company = finished_path(world)
    attachments = list(world.tables.attachments)

    response = upload(browser, company, full_raw())

    assert response.status_code == 200, response.text
    assert world.tables.attachments == attachments
    assert OWN_TRANSFER not in repr(world.tables.audit)
    assert SUPPLIER_PAYMENT not in repr(world.tables.audit)


# --- веб: ошибки (REQ-FUN-010) ----------------------------------------------


def no_company_operations() -> bytes:
    lines = document(
        amount="1000.00",
        payer_inn=OTHER_INN,
        receiver_inn=BUYER_INN,
        receiver_name=BUYER_NAME,
        purpose=SALE,
        received=date(2026, 9, 1),
    )
    return statement_text([lines], date(2025, 10, 1), FULL_END).encode("cp1251")


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"", MSG_EMPTY),
        (b"1CClientBankExchange\r\n" + b" " * MAX_STATEMENT_BYTES, MSG_TOO_BIG),
        ("Дата;Сумма\r\n01.09.2026;1000\r\n".encode("cp1251"), MSG_NOT_1C),
        (no_company_operations(), f"В выписке нет операций компании с ИНН {COMPANY_INN}"),
    ],
)
def test_req_fun_010_bad_file_shows_message_and_keeps_facts(raw: bytes, message: str) -> None:
    world = World()
    browser, company = finished_path(world)
    before = list(world.tables.facts)

    response = upload(browser, company, raw)

    assert response.status_code == 400
    assert message in plain(response.text)
    assert world.tables.facts == before
    assert field_value(response.text, "revenue_12m") == "24000000"


def test_req_fun_010_no_file_selected_asks_to_choose_one() -> None:
    world = World()
    browser, company = finished_path(world)
    before = list(world.tables.facts)

    response = upload(browser, company, None)

    assert response.status_code == 400
    assert MSG_EMPTY in response.text
    assert world.tables.facts == before


# --- веб: пример выписки (REQ-CON-002) --------------------------------------


def download(browser: Browser, company: UUID) -> Response:
    response: Response = browser.client.get(f"/companies/{company}/statement/sample")
    return response


def test_req_con_002_sample_download_is_a_windows_1251_attachment() -> None:
    world = World()
    browser, company = finished_path(world)

    response = download(browser, company)

    assert response.status_code == 200
    assert "windows-1251" in response.headers["content-type"].lower()
    assert "attachment" in response.headers["content-disposition"]
    assert response.content.startswith(b"1CClientBankExchange")
    assert COMPANY_INN.encode() in response.content


def test_req_con_002_sample_downloaded_twice_a_day_is_the_same() -> None:
    world = World()
    browser, company = finished_path(world)

    first = download(browser, company).content
    second = download(browser, company).content

    assert first == second


def test_req_con_002_uploaded_sample_fills_revenue_and_loans() -> None:
    world = World()
    browser, company = finished_path(world)
    raw = download(browser, company).content

    response = upload(browser, company, raw)

    assert response.status_code == 200, response.text
    assert int(field_value(response.text, "revenue_12m")) > 0
    assert checked_values(response.text, "has_loans") == ["yes"]
    assert int(field_value(response.text, "monthly_payments")) > 0


def test_req_fun_010_company_page_links_to_the_sample() -> None:
    world = World()
    browser, company = finished_path(world)

    html = browser.client.get(f"/companies/{company}").text

    assert f'href="/companies/{company}/statement/sample"' in html
    assert "Скачать пример выписки для этой компании" in html
    assert f'action="/companies/{company}/statement"' in html


# --- веб: доступ (REQ-FUN-010) ----------------------------------------------


def test_req_fun_010_stranger_cannot_upload_a_statement() -> None:
    world = World()
    _, company = finished_path(world)
    stranger = signed_in(world, "boris@example.ru")
    before = list(world.tables.facts)

    response = stranger.client.post(
        f"/companies/{company}/statement",
        data={"csrf": stranger.csrf("/companies/new")},
        files={"file": ("выписка.txt", full_raw(), "text/plain")},
    )

    assert response.status_code == 404
    assert world.tables.facts == before


def test_req_fun_010_stranger_cannot_download_the_sample() -> None:
    world = World()
    _, company = finished_path(world)
    stranger = signed_in(world, "boris@example.ru")

    response = download(stranger, company)

    assert response.status_code == 404
    assert COMPANY_INN.encode() not in response.content
