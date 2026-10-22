from datetime import date
from decimal import Decimal

from app.domain.base import value_object
from app.domain.credit import MAX_POINTS, MIN_POINTS, RiskScore
from app.domain.facts import HISTORY_NONE, FactCode
from app.logic.snapshot import Snapshot

BASE_POINTS = 50
MONTHS_IN_YEAR = 12
DAYS_IN_MONTH = Decimal("30.4375")

# Пороги и баллы: рабочие гипотезы прототипа, описаны в docs/architecture/scoring.md.
AGE_RULES = ((6, -15, "Компании меньше полугода"), (24, 0, ""), (60, 8, "Компании больше двух лет"))
AGE_MAX_POINTS = 15
AGE_MAX_REASON = "Компании больше пяти лет"
REVENUE_RULES = (
    (Decimal(100_000), -10, "Низкая среднемесячная выручка"),
    (Decimal(500_000), 0, ""),
    (Decimal(2_000_000), 8, "Среднемесячная выручка выше полумиллиона"),
)
REVENUE_MAX_POINTS = 15
REVENUE_MAX_REASON = "Среднемесячная выручка выше двух миллионов"
BUREAU_RULES = (
    (450, -15, "Низкий кредитный рейтинг"),
    (600, 0, ""),
    (750, 8, "Хороший кредитный рейтинг"),
)
BUREAU_MAX_POINTS = 20
BUREAU_MAX_REASON = "Отличный кредитный рейтинг"
DELINQUENCY_PENALTY = 10
DELINQUENCY_MAX_PENALTY = 30
REASON_DELINQUENCIES = "Есть просрочки за последний год"
REASON_HEAVY_DEBT = "Высокая долговая нагрузка"
REASON_MODERATE_DEBT = "Заметная долговая нагрузка"
REASON_TAX_DEBT = "Есть задолженность по налогам"
HEAVY_DEBT_LOAD = Decimal("0.5")
MODERATE_DEBT_LOAD = Decimal("0.3")
TAX_DEBT_PENALTY = 10
HEAVY_DEBT_PENALTY = 15
MODERATE_DEBT_PENALTY = 7


@value_object
class Adjustment:
    points: int
    reason: str


def _by_thresholds(
    value: Decimal,
    rules: tuple[tuple[Decimal | int, int, str], ...],
    top: Adjustment,
) -> Adjustment:
    for limit, points, reason in rules:
        if value < limit:
            return Adjustment(points=points, reason=reason)
    return top


def _age_months(registered: date, today: date) -> int:
    return int(Decimal((today - registered).days) / DAYS_IN_MONTH)


def _age(snapshot: Snapshot, today: date) -> Adjustment:
    registered = snapshot.find_date(FactCode.REGISTRATION_DATE)
    if registered is None:
        return Adjustment(points=0, reason="")
    months = _age_months(registered, today)
    top = Adjustment(points=AGE_MAX_POINTS, reason=AGE_MAX_REASON)
    return _by_thresholds(Decimal(months), AGE_RULES, top)


def _revenue(monthly: Decimal) -> Adjustment:
    top = Adjustment(points=REVENUE_MAX_POINTS, reason=REVENUE_MAX_REASON)
    return _by_thresholds(monthly, REVENUE_RULES, top)


def _bureau(snapshot: Snapshot) -> Adjustment:
    history = snapshot.find_text(FactCode.BUREAU_HISTORY)
    score = snapshot.find_int(FactCode.BUREAU_SCORE)
    if history is None or history == HISTORY_NONE or score is None:
        return Adjustment(points=0, reason="")
    top = Adjustment(points=BUREAU_MAX_POINTS, reason=BUREAU_MAX_REASON)
    return _by_thresholds(Decimal(score), BUREAU_RULES, top)


def _delinquencies(snapshot: Snapshot) -> Adjustment:
    count = snapshot.find_int(FactCode.BUREAU_DELINQUENCIES_12M) or 0
    if count == 0:
        return Adjustment(points=0, reason="")
    penalty = min(count * DELINQUENCY_PENALTY, DELINQUENCY_MAX_PENALTY)
    return Adjustment(points=-penalty, reason=REASON_DELINQUENCIES)


def monthly_obligations(snapshot: Snapshot) -> Decimal:
    """Ежемесячные платежи по кредитам: данные БКИ надёжнее слов клиента."""
    bureau = snapshot.find_money(FactCode.BUREAU_MONTHLY_PAYMENTS)
    declared = snapshot.find_money(FactCode.DECLARED_MONTHLY_PAYMENTS)
    chosen = bureau if bureau is not None else declared
    return chosen.amount if chosen is not None else Decimal(0)


def _debt_load(snapshot: Snapshot, monthly_revenue: Decimal) -> Adjustment:
    if monthly_revenue <= 0:
        return Adjustment(points=0, reason="")
    load = monthly_obligations(snapshot) / monthly_revenue
    if load > HEAVY_DEBT_LOAD:
        return Adjustment(points=-HEAVY_DEBT_PENALTY, reason=REASON_HEAVY_DEBT)
    if load > MODERATE_DEBT_LOAD:
        return Adjustment(points=-MODERATE_DEBT_PENALTY, reason=REASON_MODERATE_DEBT)
    return Adjustment(points=0, reason="")


def _tax_debt(snapshot: Snapshot) -> Adjustment:
    if snapshot.find_bool(FactCode.HAS_TAX_DEBT):
        return Adjustment(points=-TAX_DEBT_PENALTY, reason=REASON_TAX_DEBT)
    return Adjustment(points=0, reason="")


def find_monthly_revenue(snapshot: Snapshot) -> Decimal | None:
    revenue = snapshot.find_money(FactCode.REVENUE_12M)
    return revenue.amount / MONTHS_IN_YEAR if revenue is not None else None


def find_risk(snapshot: Snapshot, today: date) -> RiskScore | None:
    """Оценка риска 0–100 по явному набору правил; без выручки оценки нет."""
    monthly = find_monthly_revenue(snapshot)
    if monthly is None:
        return None
    adjustments = (
        _age(snapshot, today),
        _revenue(monthly),
        _bureau(snapshot),
        _delinquencies(snapshot),
        _debt_load(snapshot, monthly),
        _tax_debt(snapshot),
    )
    points = BASE_POINTS + sum(adjustment.points for adjustment in adjustments)
    reasons = tuple(adjustment.reason for adjustment in adjustments if adjustment.reason)
    return RiskScore(points=max(MIN_POINTS, min(MAX_POINTS, points)), reasons=reasons)
