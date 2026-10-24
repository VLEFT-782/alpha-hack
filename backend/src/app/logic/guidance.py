"""План действий и смысл условий для бизнеса клиента (docs/features/guided-experience/spec.md).

Всё строится только из того, что клиент и так видит: условия продукта и критерии подбора
(платёж не больше 40% выручки, пределы суммы и срока, порог оценки). Скрытые пороги банка
(лимит автоматического одобрения, доля платежа для автоматики, причины передачи специалисту) здесь
не используются. Числа и формулировки — ориентиры, а не обещание решения.
"""

from decimal import ROUND_DOWN, Decimal

from app.domain.base import value_object
from app.domain.credit import (
    NeedRequest,
    OfferVerdict,
    Product,
    RiskScore,
    Suitable,
    Terms,
    Unsuitable,
)
from app.domain.money import KOPECK, Money, TermMonths
from app.logic.decision import REJECT_DELINQUENCIES, DecisionInput
from app.logic.formatting import format_money
from app.logic.offers import (
    MAX_PAYMENT_SHARE,
    MONTHS_IN_YEAR,
    PERCENT,
    annual_rate,
    monthly_payment,
)
from app.logic.scoring import (
    REASON_DELINQUENCIES,
    REASON_HEAVY_DEBT,
    REASON_MODERATE_DEBT,
    REASON_TAX_DEBT,
)

AMOUNT_STEP = Decimal(10_000)
LONGER_BY_MONTHS = 12
LIGHT_SHARE = Decimal("0.2")
# Граница 35%, а не 30%: 30% — скрытый порог автоматического одобрения (ADR-0020), смена
# формулировки ровно на нём выдала бы его клиенту.
NOTICEABLE_SHARE = Decimal("0.35")

DELAY_ADVICE = (
    "Подайте заявку позже: когда платежи год будут идти без просрочек, банк рассмотрит её иначе."
)
FACTOR_ADVICE = {
    REASON_TAX_DEBT: "Погасите задолженность по налогам: она снижает оценку риска.",
    REASON_HEAVY_DEBT: (
        "Снизьте текущие платежи по кредитам, например досрочно закройте часть долга: "
        "высокая долговая нагрузка снижает оценку."
    ),
    REASON_MODERATE_DEBT: (
        "Заметная долговая нагрузка снижает оценку: платежи по текущим кредитам лучше уменьшить."
    ),
    REASON_DELINQUENCIES: "Платите без просрочек: за последний год они снижают оценку риска.",
}
CONCLUSIONS = (
    (
        LIGHT_SHARE,
        "Платёж лёгкий для бизнеса: запас выручки после платежей {remaining} в месяц.",
    ),
    (
        NOTICEABLE_SHARE,
        "Платёж посильный: запас выручки после платежей {remaining} в месяц.",
    ),
    (
        MAX_PAYMENT_SHARE,
        "Платёж заметный, но посильный: запас выручки после платежей {remaining} в месяц.",
    ),
)
OVER_LIMIT_CONCLUSION = (
    "Платёж выше 40% среднемесячной выручки: по критериям подбора такой вариант не подходит, "
    "уменьшите сумму или увеличьте срок."
)


@value_object
class PlanStep:
    """Шаг плана: текст и, если шаг можно выполнить на экране подбора, сумма и срок для ссылки."""

    text: str
    target: NeedRequest | None = None


@value_object
class LongerTerm:
    term: TermMonths
    payment_decrease: Money
    overpayment_increase: Money


@value_object
class BusinessMeaning:
    payment: Money
    payment_share: Decimal
    remaining: Money
    total: Money
    overpayment: Money
    longer: LongerTerm | None
    conclusion: str


def payment_budget(monthly_revenue: Decimal) -> Decimal:
    """Наибольший платёж в месяц, который укладывается в критерий подбора."""
    return monthly_revenue * MAX_PAYMENT_SHARE


def _present_value(payment: Decimal, rate: Decimal, months: int) -> Decimal:
    monthly_rate = rate / PERCENT / MONTHS_IN_YEAR
    if monthly_rate == 0:
        return payment * months
    return payment * (1 - (1 + monthly_rate) ** -months) / monthly_rate


def largest_fitting_amount(
    product: Product, rate: Decimal, term: TermMonths, monthly_revenue: Decimal
) -> Money | None:
    """Наибольшая сумма на этом сроке, при которой платёж не больше 40% выручки; пусто, если
    даже минимальная сумма продукта не укладывается."""
    present = _present_value(payment_budget(monthly_revenue), rate, term.value)
    capped = min(present, product.max_amount.amount)
    rounded = (capped / AMOUNT_STEP).to_integral_value(rounding=ROUND_DOWN) * AMOUNT_STEP
    while rounded >= product.min_amount.amount:
        candidate = Money(amount=rounded)
        if monthly_payment(candidate, term, rate).amount <= payment_budget(monthly_revenue):
            return candidate
        rounded -= AMOUNT_STEP
    return None


def shortest_fitting_term(
    product: Product, rate: Decimal, need: NeedRequest, monthly_revenue: Decimal
) -> TermMonths | None:
    """Наименьший срок дольше запрошенного, при котором платёж укладывается в критерий подбора."""
    budget = payment_budget(monthly_revenue)
    for months in range(need.term.value + 1, product.max_term.value + 1):
        term = TermMonths(value=months)
        if monthly_payment(need.amount, term, rate).amount <= budget:
            return term
    return None


def _clamped(product: Product, need: NeedRequest) -> NeedRequest:
    amount = min(max(need.amount.amount, product.min_amount.amount), product.max_amount.amount)
    term = min(max(need.term.value, product.min_term.value), product.max_term.value)
    return NeedRequest(amount=Money(amount=amount), term=TermMonths(value=term))


def _limits_step(product: Product, need: NeedRequest) -> PlanStep | None:
    fitted = _clamped(product, need)
    if fitted == need:
        return None
    text = (
        f"В границах продукта: сумма от {format_money(product.min_amount)} "
        f"до {format_money(product.max_amount)}, срок от {product.min_term.value} "
        f"до {product.max_term.value} мес. Ориентир: {format_money(fitted.amount)} "
        f"на {fitted.term.value} мес."
    )
    return PlanStep(text=text, target=fitted)


def _payment_steps(
    product: Product, need: NeedRequest, rate: Decimal, monthly_revenue: Decimal
) -> tuple[PlanStep, ...]:
    if monthly_payment(need.amount, need.term, rate).amount <= payment_budget(monthly_revenue):
        return ()
    steps = []
    amount = largest_fitting_amount(product, rate, need.term, monthly_revenue)
    if amount is not None and amount.amount < need.amount.amount:
        steps.append(
            PlanStep(
                text=(
                    f"Снизьте сумму до {format_money(amount)}: платёж войдёт в 40% "
                    "среднемесячной выручки."
                ),
                target=NeedRequest(amount=amount, term=need.term),
            )
        )
    term = shortest_fitting_term(product, rate, need, monthly_revenue)
    if term is not None:
        steps.append(
            PlanStep(
                text=(
                    f"Увеличьте срок до {term.value} мес.: платёж войдёт в 40% "
                    "среднемесячной выручки."
                ),
                target=NeedRequest(amount=need.amount, term=term),
            )
        )
    return tuple(steps)


def _alternative_step(
    product: Product, verdicts: tuple[OfferVerdict, ...], need: NeedRequest
) -> PlanStep | None:
    for verdict in verdicts:
        if isinstance(verdict, Suitable) and verdict.product.code != product.code:
            text = (
                f"Подходящий вариант: «{verdict.product.title}», платёж "
                f"{format_money(verdict.monthly_payment)} в месяц."
            )
            return PlanStep(text=text, target=need)
    return None


def offers_plan(
    verdict: Unsuitable,
    verdicts: tuple[OfferVerdict, ...],
    need: NeedRequest,
    score: RiskScore,
    monthly_revenue: Decimal,
) -> tuple[PlanStep, ...]:
    """Шаги для продукта, который не подходит под запрос: границы, платёж, другой продукт."""
    product = verdict.product
    steps: list[PlanStep] = []
    limits = _limits_step(product, need)
    if limits is not None:
        steps.append(limits)
    fitted = _clamped(product, need)
    rate = annual_rate(product, score)
    steps.extend(_payment_steps(product, fitted, rate, monthly_revenue))
    if score.points < product.min_score:
        alternative = _alternative_step(product, verdicts, need)
        if alternative is not None:
            steps.append(alternative)
    return tuple(steps)


def _rejection_amount_step(data: DecisionInput) -> PlanStep:
    """Шаг с суммой после отказа: никогда не больше запрошенной суммы."""
    terms = data.terms
    fitting = largest_fitting_amount(
        data.product, terms.annual_rate, terms.term, data.monthly_revenue
    )
    if fitting is not None and fitting.amount < terms.amount.amount:
        return PlanStep(
            text=(
                f"Снизьте сумму до {format_money(fitting)} на {terms.term.value} мес.: "
                "платёж войдёт в 40% среднемесячной выручки."
            ),
            target=NeedRequest(amount=fitting, term=terms.term),
        )
    return PlanStep(
        text=(
            f"По критериям подбора сумма {format_money(terms.amount)} подходит: платёж не больше "
            "40% среднемесячной выручки, отказ связан с оценкой риска, а не с суммой. "
            "На экране подбора видно, как меньшая сумма уменьшит платёж."
        ),
        target=NeedRequest(amount=terms.amount, term=terms.term),
    )


def rejection_plan(data: DecisionInput, reasons: tuple[str, ...]) -> tuple[PlanStep, ...]:
    """Шаги для отказанной заявки: сумма по критериям подбора и совет по факторам оценки;
    при отказе по просрочкам суммой ничего не изменить, остаётся совет подать заявку позже."""
    if data.delinquencies >= REJECT_DELINQUENCIES:
        return (PlanStep(text=DELAY_ADVICE),)
    steps = [_rejection_amount_step(data)]
    advice = (FACTOR_ADVICE[reason] for reason in reasons if reason in FACTOR_ADVICE)
    steps.extend(PlanStep(text=text) for text in advice)
    return tuple(steps)


def _longer_term(terms: Terms, product: Product) -> LongerTerm | None:
    months = terms.term.value + LONGER_BY_MONTHS
    if months > product.max_term.value:
        return None
    term = TermMonths(value=months)
    payment = monthly_payment(terms.amount, term, terms.annual_rate)
    base = terms.monthly_payment.amount
    over = (payment.amount * months - terms.amount.amount) - (
        base * terms.term.value - terms.amount.amount
    )
    return LongerTerm(
        term=term,
        payment_decrease=Money(amount=max(base - payment.amount, Decimal(0))),
        overpayment_increase=Money(amount=max(over, Decimal(0)).quantize(KOPECK)),
    )


def _conclusion(share: Decimal, remaining: Money) -> str:
    for limit, text in CONCLUSIONS:
        if share <= limit:
            return text.format(remaining=format_money(remaining))
    return OVER_LIMIT_CONCLUSION


def business_meaning(
    terms: Terms, product: Product, monthly_revenue: Decimal, obligations: Decimal
) -> BusinessMeaning | None:
    """Что условия значат для бизнеса: доля выручки, остаток, переплата, срок подольше."""
    if monthly_revenue <= 0:
        return None
    payment = terms.monthly_payment
    share = payment.amount / monthly_revenue
    remaining = Money(amount=max(monthly_revenue - payment.amount - obligations, Decimal(0)))
    total = (payment.amount * terms.term.value).quantize(KOPECK)
    return BusinessMeaning(
        payment=payment,
        payment_share=share,
        remaining=remaining,
        total=Money(amount=total),
        overpayment=Money(amount=max(total - terms.amount.amount, Decimal(0))),
        longer=_longer_term(terms, product),
        conclusion=_conclusion(share, remaining),
    )


def suitable_meaning(
    verdict: Suitable, monthly_revenue: Decimal, obligations: Decimal
) -> BusinessMeaning | None:
    terms = Terms(
        amount=verdict.amount,
        term=verdict.term,
        annual_rate=verdict.annual_rate,
        monthly_payment=verdict.monthly_payment,
    )
    return business_meaning(terms, verdict.product, monthly_revenue, obligations)
