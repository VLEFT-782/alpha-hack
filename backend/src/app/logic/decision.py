"""Кредитное решение по заявке: отдельный шаг после оценки риска (REQ-FUN-014).

Правила и числа описаны в docs/architecture/scoring.md, раздел «Решение по заявке»; это рабочие
гипотезы прототипа, на реальных данных не калибровались.
"""

import math
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum

from app.domain.base import value_object
from app.domain.credit import Application, Product, RiskScore, SnapshotEntry, Terms
from app.domain.facts import HISTORY_PRESENT, FactCode, FactValue
from app.domain.money import Money, TermMonths
from app.logic.offers import MONTHS_IN_YEAR, PERCENT, annual_rate, monthly_payment

AUTO_APPROVE_FROM = 70
AUTO_REJECT_BELOW = 35
REJECT_DELINQUENCIES = 3
AUTO_PAYMENT_SHARE = Decimal("0.3")
PROBABILITY_MIDPOINT = 50
PROBABILITY_SPREAD = 10
MIN_PROBABILITY = 5
MAX_PROBABILITY = 95
SUGGESTION_STEP = Decimal(10_000)

APPROVED_NOTE = "Заявка одобрена. Перейдите к оформлению договора."
WAIT_NOTE = "Ожидайте решения: ответ появится здесь, обновлять страницу не нужно."
DELINQUENCY_NOTE = (
    "Банк не может одобрить кредит: за последний год были просрочки по кредитам. "
    "Подайте заявку снова, когда платежи год будут идти без просрочек."
)
RISK_NOTE = (
    "Банк не может одобрить кредит: по совокупности данных риск слишком высок. "
    "Можно попробовать меньшую сумму или другой продукт; вопросы можно задать в чате поддержки."
)


class AutoOutcome(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    MANUAL = "manual"


@value_object
class DecisionInput:
    product: Product
    terms: Terms
    risk_points: int
    monthly_revenue: Decimal
    has_history: bool
    delinquencies: int


@value_object
class AutoDecision:
    outcome: AutoOutcome
    probability: int | None
    client_note: str
    bank_reasons: tuple[str, ...]


def _entry(snapshot: tuple[SnapshotEntry, ...], code: FactCode) -> FactValue | None:
    return next((entry.value for entry in snapshot if entry.code is code), None)


def decision_input(application: Application, product: Product) -> DecisionInput:
    """Входные данные решения берутся только из снимка заявки: решение воспроизводимо."""
    revenue = _entry(application.snapshot, FactCode.REVENUE_12M)
    delinquencies = _entry(application.snapshot, FactCode.BUREAU_DELINQUENCIES_12M)
    history = _entry(application.snapshot, FactCode.BUREAU_HISTORY)
    yearly = Decimal(str(revenue)) if revenue is not None else Decimal(0)
    return DecisionInput(
        product=product,
        terms=application.terms,
        risk_points=application.risk_points,
        monthly_revenue=yearly / MONTHS_IN_YEAR,
        has_history=history == HISTORY_PRESENT,
        delinquencies=delinquencies if isinstance(delinquencies, int) else 0,
    )


def approval_probability(points: int) -> int:
    """Ориентировочная вероятность одобрения по оценке риска: логистическая кривая, гипотеза."""
    raw = 100 / (1 + math.exp(-(points - PROBABILITY_MIDPOINT) / PROBABILITY_SPREAD))
    return max(MIN_PROBABILITY, min(MAX_PROBABILITY, round(raw)))


def _payment_share(data: DecisionInput) -> Decimal | None:
    if data.monthly_revenue <= 0:
        return None
    return data.terms.monthly_payment.amount / data.monthly_revenue


def _manual_reasons(data: DecisionInput) -> tuple[str, ...]:
    share = _payment_share(data)
    checks = (
        (
            data.risk_points < AUTO_APPROVE_FROM,
            "Оценка риска ниже порога автоматического одобрения",
        ),
        (not data.has_history, "Нет кредитной истории"),
        (
            share is None or share > AUTO_PAYMENT_SHARE,
            "Платёж больше 30% среднемесячной выручки",
        ),
        (
            data.terms.amount.amount > data.product.auto_approve_limit.amount,
            "Сумма выше лимита автоматического одобрения продукта",
        ),
    )
    return tuple(reason for failed, reason in checks if failed)


def decide(data: DecisionInput) -> AutoDecision:
    """Автоматическое решение: ясные случаи система решает сама, спорные отдаёт специалисту."""
    probability = approval_probability(data.risk_points)
    if data.delinquencies >= REJECT_DELINQUENCIES:
        reasons = ("Три и больше просрочки за 12 месяцев",)
        return AutoDecision(
            outcome=AutoOutcome.REJECT,
            probability=probability,
            client_note=DELINQUENCY_NOTE,
            bank_reasons=reasons,
        )
    if data.risk_points < AUTO_REJECT_BELOW:
        reasons = ("Оценка риска ниже порога автоматического отказа",)
        return AutoDecision(
            outcome=AutoOutcome.REJECT,
            probability=probability,
            client_note=RISK_NOTE,
            bank_reasons=reasons,
        )
    manual = _manual_reasons(data)
    if manual:
        return AutoDecision(
            outcome=AutoOutcome.MANUAL,
            probability=probability,
            client_note=WAIT_NOTE,
            bank_reasons=manual,
        )
    return AutoDecision(
        outcome=AutoOutcome.APPROVE,
        probability=probability,
        client_note=APPROVED_NOTE,
        bank_reasons=("Все условия автоматического одобрения выполнены",),
    )


def terms_for(product: Product, risk_points: int, amount: Money, term: TermMonths) -> Terms:
    """Условия по продукту для суммы и срока: ставка с надбавкой за риск, аннуитетный платёж."""
    rate = annual_rate(product, RiskScore(points=risk_points, reasons=()))
    return Terms(
        amount=amount,
        term=term,
        annual_rate=rate,
        monthly_payment=monthly_payment(amount, term, rate),
    )


def suggest_amount(product: Product, terms: Terms, monthly_revenue: Decimal) -> Money | None:
    """Подсказка специалисту: наибольшая сумма на том же сроке, которую правила одобрили бы
    автоматически по платежу и лимиту продукта (платёж не больше 30% выручки); пусто, если
    даже минимальная сумма продукта не укладывается в платёж."""
    budget = monthly_revenue * AUTO_PAYMENT_SHARE
    monthly_rate = terms.annual_rate / PERCENT / MONTHS_IN_YEAR
    months = terms.term.value
    if monthly_rate == 0:
        present = budget * months
    else:
        present = budget * (1 - (1 + monthly_rate) ** -months) / monthly_rate
    capped = min(present, product.auto_approve_limit.amount, terms.amount.amount)
    rounded = (capped / SUGGESTION_STEP).to_integral_value(rounding=ROUND_DOWN) * SUGGESTION_STEP
    if rounded < product.min_amount.amount:
        return None
    return Money(amount=rounded)
