from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from types import MappingProxyType

from app.domain.credit import RiskGrade
from app.domain.dossier import ParticipantRole, TaxSystem
from app.domain.facts import FactCode, FactKind, FactValue, definition_of
from app.domain.money import Money
from app.logic.formatting import format_money

ROLE_LABELS = MappingProxyType(
    {
        ParticipantRole.DIRECTOR: "Руководитель",
        ParticipantRole.OWNER: "Собственник",
        ParticipantRole.ACCOUNTANT: "Главный бухгалтер",
        ParticipantRole.OTHER: "Другая роль",
    }
)

TAX_LABELS = MappingProxyType(
    {
        TaxSystem.USN_INCOME: "УСН «доходы»",
        TaxSystem.USN_INCOME_EXPENSES: "УСН «доходы минус расходы»",
        TaxSystem.OSNO: "ОСНО",
        TaxSystem.PATENT: "Патент",
        TaxSystem.OTHER: "Другая",
    }
)

GRADE_LABELS = MappingProxyType(
    {
        RiskGrade.LOW: "низкий",
        RiskGrade.MEDIUM: "средний",
        RiskGrade.HIGH: "высокий",
    }
)

STATUS_LABELS = MappingProxyType({"active": "Действует", "liquidated": "Ликвидирована"})
HISTORY_LABELS = MappingProxyType({"present": "Есть", "none": "Нет кредитной истории"})
YES = "Да"
NO = "Нет"


def role_label(raw: str) -> str:
    try:
        return ROLE_LABELS[ParticipantRole(raw)]
    except ValueError:
        return raw


def tax_label(raw: str) -> str:
    try:
        return TAX_LABELS[TaxSystem(raw)]
    except ValueError:
        return raw


def money_text(value: Money | Decimal | str) -> str:
    amount = value.amount if isinstance(value, Money) else Decimal(value)
    return format_money(Money(amount=amount))


def date_text(raw: str) -> str:
    return date.fromisoformat(raw).strftime("%d.%m.%Y")


def _bool_text(value: FactValue) -> str:
    return YES if value is True else NO


def _label_from(labels: Mapping[str, str]) -> Callable[[str], str]:
    return lambda raw: labels.get(raw, raw)


_KIND_FORMATTERS: Mapping[FactKind, Callable[[FactValue], str]] = MappingProxyType(
    {
        FactKind.BOOLEAN: _bool_text,
        FactKind.MONEY: lambda value: money_text(str(value)),
        FactKind.DATE: lambda value: date_text(str(value)),
    }
)

_CODE_FORMATTERS: Mapping[FactCode, Callable[[str], str]] = MappingProxyType(
    {
        FactCode.CLIENT_ROLE: role_label,
        FactCode.TAX_SYSTEM: tax_label,
        FactCode.REGISTRY_STATUS: _label_from(STATUS_LABELS),
        FactCode.BUREAU_HISTORY: _label_from(HISTORY_LABELS),
    }
)


def fact_value_text(code: FactCode, value: FactValue) -> str:
    """Значение факта для показа клиенту."""
    by_kind = _KIND_FORMATTERS.get(definition_of(code).kind)
    if by_kind is not None:
        return by_kind(value)
    return _CODE_FORMATTERS.get(code, str)(str(value))
