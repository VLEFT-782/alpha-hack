from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from app.domain.base import InvariantError
from app.domain.facts import (
    Fact,
    FactCode,
    FactDraft,
    FactKind,
    SourceKind,
    Trust,
    value_fits,
)
from app.domain.identity import (
    InnKind,
    parse_email,
    parse_inn,
    parse_person_name,
    parse_phone,
    with_checksum,
)
from app.domain.money import Money, TermMonths, parse_money

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)


def test_valid_legal_entity_inn_is_accepted() -> None:
    # REQ-FUN-006: ИНН проверяется локально до запроса к реестру.
    inn = parse_inn(with_checksum("770812345"))
    assert inn.kind is InnKind.LEGAL_ENTITY


def test_valid_entrepreneur_inn_is_accepted() -> None:
    inn = parse_inn(with_checksum("7708123456"))
    assert inn.kind is InnKind.ENTREPRENEUR


@pytest.mark.parametrize(
    "raw",
    ["", "abc", "123", "7708123451", "770812345", "77081234567", "٧٧٠٨١٢٣٤٥٠"],
)
def test_invalid_inn_is_rejected(raw: str) -> None:
    with pytest.raises(InvariantError):
        parse_inn(raw)


def test_inn_with_surrounding_spaces_is_trimmed() -> None:
    valid = with_checksum("770812345")
    assert parse_inn(f"  {valid} ").value == valid


def test_email_is_lowercased() -> None:
    assert parse_email(" Anna@Example.RU ").value == "anna@example.ru"


@pytest.mark.parametrize("raw", ["", "anna", "anna@", "@example.ru", "a b@example.ru"])
def test_invalid_email_is_rejected(raw: str) -> None:
    with pytest.raises(InvariantError):
        parse_email(raw)


@pytest.mark.parametrize("raw", ["+7 900 000-00-00", "8 (900) 000 00 00", "9000000000"])
def test_phone_is_normalized(raw: str) -> None:
    assert parse_phone(raw).value == "+79000000000"


@pytest.mark.parametrize("raw", ["", "123", "+7 900 000-00", "+1 900 000-00-00"])
def test_invalid_phone_is_rejected(raw: str) -> None:
    with pytest.raises(InvariantError):
        parse_phone(raw)


def test_person_name_without_patronymic() -> None:
    name = parse_person_name("Иванова", "Анна", "  ")
    assert name.patronymic is None
    assert name.full == "Иванова Анна"


@pytest.mark.parametrize("last", ["", "Иван0ва", "<script>"])
def test_invalid_person_name_is_rejected(last: str) -> None:
    with pytest.raises(InvariantError):
        parse_person_name(last, "Анна", "")


@pytest.mark.parametrize("raw", ["-1", "abc", ""])
def test_invalid_money_is_rejected(raw: str) -> None:
    with pytest.raises(InvariantError):
        parse_money(raw)


def test_money_accepts_spaces_and_comma() -> None:
    assert parse_money("1 500 000,50").amount == Decimal("1500000.50")


def test_money_cannot_become_negative_by_replace() -> None:
    money = Money(amount=Decimal(1))
    with pytest.raises(InvariantError):
        replace(money, amount=Decimal(-5))


@pytest.mark.parametrize("value", [0, 121, -3])
def test_term_outside_bounds_is_rejected(value: int) -> None:
    with pytest.raises(InvariantError):
        TermMonths(value=value)


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        (FactKind.INTEGER, 5, True),
        (FactKind.INTEGER, True, False),
        (FactKind.BOOLEAN, True, True),
        (FactKind.BOOLEAN, 1, False),
        (FactKind.MONEY, "100.50", True),
        (FactKind.MONEY, "-1", False),
        (FactKind.MONEY, "abc", False),
        (FactKind.DATE, "2020-02-30", False),
        (FactKind.DATE, "2020-02-28", True),
        (FactKind.TEXT, "", False),
        (FactKind.TEXT, "строка", True),
    ],
)
def test_fact_value_must_fit_parameter_kind(
    *, kind: FactKind, value: str | int | bool, expected: bool
) -> None:
    assert value_fits(kind, value) is expected


def test_draft_with_wrong_value_type_cannot_be_created() -> None:
    with pytest.raises(InvariantError):
        FactDraft(
            code=FactCode.EMPLOYEES_COUNT,
            value="много",
            source=SourceKind.CLIENT,
            trust=Trust.DECLARED,
        )


def test_fact_expiry_must_be_after_obtaining() -> None:
    with pytest.raises(InvariantError):
        Fact(
            id=UUID(int=1),
            company_id=UUID(int=2),
            code=FactCode.LEGAL_NAME,
            value="ООО",
            source=SourceKind.REGISTRY,
            trust=Trust.VERIFIED,
            obtained_at=NOW,
            expires_at=NOW - timedelta(days=1),
        )


def test_fact_time_must_have_timezone() -> None:
    with pytest.raises(InvariantError):
        Fact(
            id=UUID(int=1),
            company_id=UUID(int=2),
            code=FactCode.LEGAL_NAME,
            value="ООО",
            source=SourceKind.REGISTRY,
            trust=Trust.VERIFIED,
            obtained_at=datetime(2026, 10, 21, 12, 0),  # noqa: DTZ001 — проверяем отказ
        )
