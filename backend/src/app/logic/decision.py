"""Кредитное решение по заявке: отдельный шаг после оценки риска (REQ-FUN-014).

Правила и числа описаны в docs/architecture/scoring.md, раздел «Решение по заявке»; это рабочие
гипотезы прототипа, на реальных данных не калибровались.
"""

import math
from dataclasses import replace
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum

from app.domain.base import value_object
from app.domain.credit import Application, Product, RiskScore, SnapshotEntry, Terms
from app.domain.facts import HISTORY_PRESENT, FactCode, FactValue
from app.domain.money import Money, TermMonths
from app.domain.policy import BUILTIN_POLICY, PolicyParams
from app.logic.formatting import format_money, format_percent
from app.logic.offers import MONTHS_IN_YEAR, PERCENT, annual_rate, monthly_payment

RULES_VERSION = "decision-1"
# Встроенная политика `decision-1`; версии кредитной политики меняют эти пороги без кода.
AUTO_APPROVE_FROM = BUILTIN_POLICY.auto_approve_from
AUTO_REJECT_BELOW = BUILTIN_POLICY.auto_reject_below
REJECT_DELINQUENCIES = BUILTIN_POLICY.reject_delinquencies
AUTO_PAYMENT_SHARE = BUILTIN_POLICY.auto_payment_share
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
    policy: PolicyParams | None = None

    @property
    def rules(self) -> PolicyParams:
        """Действующие пороги: переданная версия политики или встроенная `decision-1`."""
        return self.policy or builtin_policy()


def builtin_policy() -> PolicyParams:
    """Встроенная политика из констант модуля: читаются в момент расчёта."""
    return PolicyParams(
        auto_approve_from=AUTO_APPROVE_FROM,
        auto_reject_below=AUTO_REJECT_BELOW,
        reject_delinquencies=REJECT_DELINQUENCIES,
        auto_payment_share=AUTO_PAYMENT_SHARE,
    )


@value_object
class AutoDecision:
    outcome: AutoOutcome
    probability: int | None
    client_note: str
    bank_reasons: tuple[str, ...]


def _entry(snapshot: tuple[SnapshotEntry, ...], code: FactCode) -> FactValue | None:
    return next((entry.value for entry in snapshot if entry.code is code), None)


def decision_input(
    application: Application, product: Product, policy: PolicyParams | None = None
) -> DecisionInput:
    """Входные данные решения берутся только из снимка заявки: решение воспроизводимо."""
    revenue = _entry(application.snapshot, FactCode.REVENUE_12M)
    delinquencies = _entry(application.snapshot, FactCode.BUREAU_DELINQUENCIES_12M)
    history = _entry(application.snapshot, FactCode.BUREAU_HISTORY)
    yearly = Decimal(str(revenue)) if revenue is not None else Decimal(0)
    return DecisionInput(
        product=product,
        terms=application.decision_terms or application.terms,
        risk_points=application.risk_points,
        monthly_revenue=yearly / MONTHS_IN_YEAR,
        has_history=history == HISTORY_PRESENT,
        delinquencies=delinquencies if isinstance(delinquencies, int) else 0,
        policy=policy,
    )


def approval_probability(points: int) -> int:
    """Ориентировочная вероятность одобрения по оценке риска: логистическая кривая, гипотеза."""
    raw = 100 / (1 + math.exp(-(points - PROBABILITY_MIDPOINT) / PROBABILITY_SPREAD))
    return max(MIN_PROBABILITY, min(MAX_PROBABILITY, round(raw)))


def _whole_percent(share: Decimal) -> str:
    return f"{(share * PERCENT).quantize(Decimal(1))}%"


def _payment_share(data: DecisionInput) -> Decimal | None:
    if data.monthly_revenue <= 0:
        return None
    return data.terms.monthly_payment.amount / data.monthly_revenue


def _manual_reasons(data: DecisionInput) -> tuple[str, ...]:
    share = _payment_share(data)
    rules = data.rules
    payment_limit = format_percent(rules.auto_payment_share * PERCENT)
    checks = (
        (
            data.risk_points < rules.auto_approve_from,
            "Оценка риска ниже порога автоматического одобрения",
        ),
        (not data.has_history, "Нет кредитной истории"),
        (
            share is None or share > rules.auto_payment_share,
            f"Платёж больше {payment_limit} среднемесячной выручки",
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
    rules = data.rules
    if data.delinquencies >= rules.reject_delinquencies:
        reasons = (
            "Три и больше просрочки за 12 месяцев"
            if rules.reject_delinquencies == REJECT_DELINQUENCIES
            else f"Просрочек за 12 месяцев: не меньше {rules.reject_delinquencies}",
        )
        return AutoDecision(
            outcome=AutoOutcome.REJECT,
            probability=probability,
            client_note=DELINQUENCY_NOTE,
            bank_reasons=reasons,
        )
    if data.risk_points < rules.auto_reject_below:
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


class FailMeans(StrEnum):
    """К чему ведёт невыполненное правило."""

    REJECT = "reject"
    MANUAL = "manual"


@value_object
class RuleCheck:
    """Одно правило решения: что сравнивали, с каким порогом, выполнено ли и что будет иначе."""

    title: str
    value: str
    threshold: str
    passed: bool
    fail_means: FailMeans


def _percent(share: Decimal | None) -> str:
    if share is None:
        return "не рассчитан: нет выручки"
    return f"{(share * PERCENT).quantize(Decimal('0.1'))}%".replace(".", ",")


def explain(data: DecisionInput) -> tuple[RuleCheck, ...]:
    """Правила автоматического решения по шагам в том порядке, в котором их применяет `decide`."""
    share = _payment_share(data)
    rules = data.rules
    return (
        RuleCheck(
            title="Просрочки за 12 месяцев",
            value=str(data.delinquencies),
            threshold=f"меньше {rules.reject_delinquencies}",
            passed=data.delinquencies < rules.reject_delinquencies,
            fail_means=FailMeans.REJECT,
        ),
        RuleCheck(
            title="Оценка риска для автоматического отказа",
            value=str(data.risk_points),
            threshold=f"не ниже {rules.auto_reject_below}",
            passed=data.risk_points >= rules.auto_reject_below,
            fail_means=FailMeans.REJECT,
        ),
        RuleCheck(
            title="Оценка риска для автоматического одобрения",
            value=str(data.risk_points),
            threshold=f"не ниже {rules.auto_approve_from}",
            passed=data.risk_points >= rules.auto_approve_from,
            fail_means=FailMeans.MANUAL,
        ),
        RuleCheck(
            title="Кредитная история",
            value="есть" if data.has_history else "нет",
            threshold="есть",
            passed=data.has_history,
            fail_means=FailMeans.MANUAL,
        ),
        RuleCheck(
            title="Доля платежа в среднемесячной выручке",
            value=_percent(share),
            threshold=f"не больше {_percent(rules.auto_payment_share)}",
            passed=share is not None and share <= rules.auto_payment_share,
            fail_means=FailMeans.MANUAL,
        ),
        RuleCheck(
            title="Сумма и лимит автоматического одобрения продукта",
            value=format_money(data.terms.amount),
            threshold=f"не больше {format_money(data.product.auto_approve_limit)}",
            passed=data.terms.amount.amount <= data.product.auto_approve_limit.amount,
            fail_means=FailMeans.MANUAL,
        ),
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


def suggest_amount(
    product: Product, terms: Terms, monthly_revenue: Decimal, policy: PolicyParams | None = None
) -> Money | None:
    """Подсказка специалисту: наибольшая сумма на том же сроке, которую правила одобрили бы
    автоматически по платежу и лимиту продукта (платёж не больше 30% выручки); пусто, если
    даже минимальная сумма продукта не укладывается в платёж."""
    rules = policy or builtin_policy()
    budget = monthly_revenue * rules.auto_payment_share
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


def _decides_approve(
    product: Product,
    term: TermMonths,
    amount: Decimal,
    data: DecisionInput,
) -> bool:
    terms = terms_for(product, data.risk_points, Money(amount=amount), term)
    return decide(replace(data, terms=terms)).outcome is AutoOutcome.APPROVE


def instant_amount(  # noqa: PLR0913 — входы решения перечислены явно, как в DecisionInput
    product: Product,
    term: TermMonths,
    risk_points: int,
    monthly_revenue: Decimal,
    *,
    has_history: bool,
    delinquencies: int,
    policy: PolicyParams | None = None,
) -> Money | None:
    """Сумма решения сразу: наибольшая сумма с шагом 10 000 ₽ в пределах продукта, которую
    автоматическое решение одобрит. Считает тот же `decide`, поэтому не расходится с решением."""
    if risk_points < product.min_score or monthly_revenue <= 0:
        return None
    lowest = terms_for(product, risk_points, product.min_amount, term)
    data = DecisionInput(
        product=product,
        terms=lowest,
        risk_points=risk_points,
        monthly_revenue=monthly_revenue,
        has_history=has_history,
        delinquencies=delinquencies,
        policy=policy,
    )
    ceiling = suggest_amount(
        product, replace(lowest, amount=product.max_amount), monthly_revenue, policy
    )
    if ceiling is None or decide(data).outcome is not AutoOutcome.APPROVE:
        return None
    amount = ceiling.amount
    while amount >= product.min_amount.amount and not _decides_approve(product, term, amount, data):
        amount -= SUGGESTION_STEP
    return Money(amount=amount) if amount >= product.min_amount.amount else None
