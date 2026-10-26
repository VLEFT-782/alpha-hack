"""Кредитная политика: пороги автоматического решения версиями (docs/features/credit-policy)."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final
from uuid import UUID

from app.domain.base import require, value_object

MAX_POINTS: Final = 100
MAX_DELINQUENCIES: Final = 12
MIN_SHARE: Final = Decimal("0.05")
MAX_SHARE: Final = Decimal("0.40")
FIRST_NUMBER: Final = 2
MAX_NUMBER: Final = 2_147_483_647


@value_object
class PolicyParams:
    """Пороги автоматического решения: одобрение, отказ по оценке, отказ по просрочкам, платёж."""

    auto_approve_from: int
    auto_reject_below: int
    reject_delinquencies: int
    auto_payment_share: Decimal

    def __post_init__(self) -> None:
        require(
            1 <= self.auto_approve_from <= MAX_POINTS,
            "Порог автоматического одобрения: от 1 до 100",
        )
        require(
            0 <= self.auto_reject_below < self.auto_approve_from,
            "Порог автоматического отказа: от 0 и меньше порога одобрения",
        )
        require(
            1 <= self.reject_delinquencies <= MAX_DELINQUENCIES,
            "Просрочек для отказа: от 1 до 12",
        )
        require(
            self.auto_payment_share.is_finite()
            and MIN_SHARE <= self.auto_payment_share <= MAX_SHARE,
            "Доля платежа: от 5% до 40% (не больше критерия подбора)",
        )


BUILTIN_POLICY: Final = PolicyParams(
    auto_approve_from=70,
    auto_reject_below=35,
    reject_delinquencies=3,
    auto_payment_share=Decimal("0.3"),
)
BUILTIN_LABEL: Final = "decision-1"


class PolicyStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"
    DISCARDED = "discarded"


@value_object
class PolicyVersion:
    """Версия политики. Параметры после создания не меняются: меняется только состояние."""

    id: UUID
    number: int
    params: PolicyParams
    status: PolicyStatus
    note: str
    created_by: UUID
    created_at: datetime
    activated_by: UUID | None = None
    activated_at: datetime | None = None

    def __post_init__(self) -> None:
        require(
            FIRST_NUMBER <= self.number <= MAX_NUMBER,
            "Номер версии политики от 2 до 2147483647",
        )

    @property
    def label(self) -> str:
        return f"policy-{self.number}"


def label_number(label: str) -> int | None:
    """Номер версии по метке `policy-N`; для встроенной и чужих меток None."""
    prefix, _, number = label.partition("-")
    if (
        prefix != "policy"
        or not number.isascii()
        or not number.isdecimal()
        or len(number) > len(str(MAX_NUMBER))
    ):
        return None
    value = int(number)
    return value if FIRST_NUMBER <= value <= MAX_NUMBER and str(value) == number else None
