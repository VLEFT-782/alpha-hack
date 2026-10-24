"""Второе мнение для специалиста (docs/features/second-opinion/spec.md): похожие решённые
заявки, противоречия в данных и совет. Веса и пороги — рабочие гипотезы прототипа."""

import math
from decimal import Decimal
from enum import StrEnum
from typing import Final

from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus, SnapshotEntry
from app.domain.facts import HISTORY_PRESENT, FactCode, FactValue
from app.domain.money import Money
from app.logic.formatting import format_money

MONTHS_IN_YEAR: Final = 12
RISK_SCALE: Final = 20
SHARE_SCALE: Final = 0.15
LOAD_SCALE: Final = 0.2
DELINQUENCY_SCALE: Final = 2
SIMILAR_WITHIN: Final = 2.0
SIMILAR_TAKEN: Final = 20
NEAREST_SHOWN: Final = 5
MIN_SIMILAR: Final = 5
MAJORITY: Final = Decimal("0.6")
PAYMENTS_MISMATCH: Final = Decimal("0.25")
REVENUE_DROP: Final = Decimal("0.3")
PERCENT: Final = 100

FEW_SIMILAR: Final = "Похожих заявок мало ({count}): совета нет, решайте по правилам"
NO_LOANS_SAID: Final = "Клиент указал, что кредитов нет, а бюро показывает платежи {bureau} в месяц"
MIXED: Final = "Похожие заявки решались по-разному: решайте по правилам"
MAJORITY_BASIS: Final = "Так решено в {count} из {total} похожих заявок"


class Outcome(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    COUNTER = "counter"


class Advice(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    COUNTER = "counter"
    DOCUMENTS = "documents"


ADVICE_OF: Final = {
    Outcome.APPROVED: Advice.APPROVE,
    Outcome.REJECTED: Advice.REJECT,
    Outcome.COUNTER: Advice.COUNTER,
}


APPROVED_STATUSES: Final = frozenset(
    {ApplicationStatus.APPROVED, ApplicationStatus.SIGNED, ApplicationStatus.DISBURSED}
)
DECIDED_STATUSES: Final = (
    *APPROVED_STATUSES,
    ApplicationStatus.REJECTED,
    ApplicationStatus.COUNTER_OFFER,
)


def outcome_of(status: ApplicationStatus) -> Outcome | None:
    if status in {
        ApplicationStatus.APPROVED,
        ApplicationStatus.SIGNED,
        ApplicationStatus.DISBURSED,
    }:
        return Outcome.APPROVED
    if status is ApplicationStatus.REJECTED:
        return Outcome.REJECTED
    if status is ApplicationStatus.COUNTER_OFFER:
        return Outcome.COUNTER
    return None


@value_object
class Features:
    risk_points: int
    monthly_revenue: Decimal
    payment_share: Decimal
    debt_load: Decimal
    delinquencies: int
    has_history: bool


def _value(snapshot: tuple[SnapshotEntry, ...], code: FactCode) -> FactValue | None:
    return next((entry.value for entry in snapshot if entry.code is code), None)


def _money(snapshot: tuple[SnapshotEntry, ...], code: FactCode) -> Decimal | None:
    value = _value(snapshot, code)
    return Decimal(value) if isinstance(value, str) else None


def _obligations(snapshot: tuple[SnapshotEntry, ...]) -> Decimal:
    bureau = _money(snapshot, FactCode.BUREAU_MONTHLY_PAYMENTS)
    declared = _money(snapshot, FactCode.DECLARED_MONTHLY_PAYMENTS)
    chosen = bureau if bureau is not None else declared
    return chosen if chosen is not None else Decimal(0)


def features_of(application: Application) -> Features:
    snapshot = application.snapshot
    yearly = _money(snapshot, FactCode.REVENUE_12M) or Decimal(0)
    monthly = yearly / MONTHS_IN_YEAR
    delinquencies = _value(snapshot, FactCode.BUREAU_DELINQUENCIES_12M)
    return Features(
        risk_points=application.risk_points,
        monthly_revenue=monthly,
        payment_share=application.monthly_payment.amount / monthly if monthly > 0 else Decimal(0),
        debt_load=_obligations(snapshot) / monthly if monthly > 0 else Decimal(0),
        delinquencies=delinquencies if isinstance(delinquencies, int) else 0,
        has_history=_value(snapshot, FactCode.BUREAU_HISTORY) == HISTORY_PRESENT,
    )


def _revenue_gap(a: Decimal, b: Decimal) -> float:
    if a <= 0 or b <= 0:
        return 1.0
    return abs(math.log(float(a / b))) / math.log(2)


def distance(a: Features, b: Features) -> float:
    """Насколько заявки различаются: 1 — заметная для специалиста разница по одному признаку."""
    return (
        abs(a.risk_points - b.risk_points) / RISK_SCALE
        + _revenue_gap(a.monthly_revenue, b.monthly_revenue)
        + abs(float(a.payment_share - b.payment_share)) / SHARE_SCALE
        + abs(float(a.debt_load - b.debt_load)) / LOAD_SCALE
        + abs(a.delinquencies - b.delinquencies) / DELINQUENCY_SCALE
        + (0 if a.has_history == b.has_history else 1)
    )


@value_object
class Neighbour:
    application: Application
    outcome: Outcome
    distance: float


@value_object
class Opinion:
    similar: int
    approved: int
    rejected: int
    countered: int
    nearest: tuple[Neighbour, ...]
    contradictions: tuple[str, ...]
    signals: tuple[str, ...]
    advice: Advice | None
    confidence: int | None
    basis: str


def _text(amount: Decimal) -> str:
    return format_money(Money(amount=amount))


def contradictions(application: Application) -> tuple[str, ...]:
    """Расхождения слов клиента с данными бюро: повод запросить документы."""
    snapshot = application.snapshot
    declared = _money(snapshot, FactCode.DECLARED_MONTHLY_PAYMENTS)
    bureau = _money(snapshot, FactCode.BUREAU_MONTHLY_PAYMENTS)
    if declared is None or bureau is None:
        return ()
    if declared == 0 and bureau > 0:
        return (
            f"Клиент указал, что кредитов нет, а бюро показывает платежи {_text(bureau)} в месяц",
        )
    if declared > 0 and bureau > 0 and abs(declared - bureau) / bureau > PAYMENTS_MISMATCH:
        return (f"Платежи по словам клиента {_text(declared)}, по данным бюро {_text(bureau)}",)
    return ()


def signals(application: Application) -> tuple[str, ...]:
    """На что обратить внимание: не противоречие, но меняет картину."""
    snapshot = application.snapshot
    found: list[str] = []
    current = _money(snapshot, FactCode.REVENUE_12M)
    previous = _money(snapshot, FactCode.REVENUE_PREVIOUS_12M)
    if current is not None and previous and previous > 0:
        drop = (previous - current) / previous
        if drop > REVENUE_DROP:
            found.append(f"Выручка упала на {int(drop * PERCENT)}% за год")
    if _value(snapshot, FactCode.HAS_TAX_DEBT) is True:
        found.append("Клиент указал задолженность по налогам")
    return tuple(found)


def _similar(application: Application, decided: tuple[Application, ...]) -> list[Neighbour]:
    own = features_of(application)
    neighbours = [
        Neighbour(application=other, outcome=outcome, distance=distance(own, features_of(other)))
        for other in decided
        if other.id != application.id and (outcome := outcome_of(other.status)) is not None
    ]
    close = sorted(
        (n for n in neighbours if n.distance <= SIMILAR_WITHIN), key=lambda n: n.distance
    )
    return close[:SIMILAR_TAKEN]


def _advice(
    found: tuple[str, ...], similar: list[Neighbour]
) -> tuple[Advice | None, int | None, str]:
    if found:
        return Advice.DOCUMENTS, None, found[0]
    if len(similar) < MIN_SIMILAR:
        return None, None, FEW_SIMILAR.format(count=len(similar))
    for outcome in Outcome:
        count = sum(n.outcome is outcome for n in similar)
        if Decimal(count) / len(similar) >= MAJORITY:
            basis = MAJORITY_BASIS.format(count=count, total=len(similar))
            return ADVICE_OF[outcome], round(count * PERCENT / len(similar)), basis
    return None, None, MIXED


def second_opinion(application: Application, decided: tuple[Application, ...]) -> Opinion:
    similar = _similar(application, decided)
    found = contradictions(application)
    advice, confidence, basis = _advice(found, similar)
    return Opinion(
        similar=len(similar),
        approved=sum(n.outcome is Outcome.APPROVED for n in similar),
        rejected=sum(n.outcome is Outcome.REJECTED for n in similar),
        countered=sum(n.outcome is Outcome.COUNTER for n in similar),
        nearest=tuple(similar[:NEAREST_SHOWN]),
        contradictions=found,
        signals=signals(application),
        advice=advice,
        confidence=confidence,
        basis=basis,
    )
