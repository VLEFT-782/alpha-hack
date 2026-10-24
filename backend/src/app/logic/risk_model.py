"""Модель вероятности одобрения и возврата: признаки, обход деревьев, красные флаги.

Справка кредитному специалисту, решение не меняет. Модель обучена на синтетике, деревья
выгружены в JSON скриптом `backend/ml/train_risk_model.py`; здесь только чистый Python.
Описание: docs/features/neural-scoring/spec.md, ADR-0025.
"""

import math
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.domain.base import value_object
from app.domain.facts import HISTORY_NONE, FactCode, FactValue

FEATURES = (
    "business_age_months",
    "monthly_revenue",
    "monthly_cost_share",
    "monthly_debt_share",
    "active_loan_count",
    "delinquencies_12m",
    "bureau_score",
    "tax_debt",
    "loan_to_revenue",
    "cash_reserve_months",
    "stress_runway_months",
    "import_cost_share",
    "business_is_new",
)
APPROVED = "approved"
REPAID = "repaid"

MONTHS_IN_YEAR = 12
DAYS_IN_MONTH = Decimal("30.4375")
NEW_BUSINESS_MONTHS = 12
PERCENT = Decimal(100)
LOGIT_LIMIT = 30.0
ZERO_THRESHOLD = 1e-35
MISSING_NONE = 0
MISSING_ZERO = 1
MISSING_NAN = 2

# Падение продаж при стресс-проверке и доля выручки, ниже которой потери не считаются.
STRESS_REVENUE_KEPT = Decimal("0.7")
MIN_BURN_SHARE = Decimal("0.04")
MIN_RUNWAY = Decimal("0.1")
MAX_RUNWAY = Decimal(24)

# Красные флаги: пороги демонстрационные (docs/features/neural-scoring/input-and-red-flags.md).
SMALL_BUSINESS_REVENUE = Decimal(300_000)
BLOCKING_LOANS = 2
DEBT_LOAD_LIMIT = Decimal("0.5")
DELINQUENCY_LIMIT = 2
STRESS_RUNWAY_LIMIT = Decimal(3)
CUSTOMER_SHARE_LIMIT = 50
SUPPLIER_SHARE_LIMIT = 60
IMPORT_SHARE_LIMIT = 40


@value_object
class Split:
    """Узел дерева: значение признака не больше порога идёт влево, пропуск как выучено."""

    feature: int
    threshold: float
    default_left: bool
    missing_type: int
    left: "Tree"
    right: "Tree"


type Tree = float | Split


@value_object
class CheckCase:
    features: tuple[float | None, ...]
    approved: float
    repaid: float


@value_object
class RiskModel:
    version: str
    trained_on: str
    features: tuple[str, ...]
    trees: Mapping[str, tuple[Tree, ...]]
    check_cases: tuple[CheckCase, ...]


@value_object
class RedFlag:
    code: str
    message: str
    observed: str
    threshold: str


@value_object
class Assessment:
    model_version: str
    approval: int
    repayment: int
    approval_with_rule: int
    rule_blocks_auto: bool
    flags: tuple[RedFlag, ...]


@value_object
class _Derived:
    """Числа заявки, из которых строятся и признаки модели, и красные флаги."""

    monthly_revenue: Decimal
    age_months: int | None
    is_new: bool | None
    payments: Decimal
    expenses: Decimal | None
    reserve: Decimal | None
    loans: int | None
    delinquencies: int | None
    bureau_score: int | None
    tax_debt: bool | None
    loan_to_revenue: Decimal
    customer_share: int | None
    supplier_share: int | None
    import_share: int | None

    @property
    def debt_share(self) -> Decimal:
        return self.payments / self.monthly_revenue

    @property
    def outflow(self) -> Decimal | None:
        return None if self.expenses is None else self.expenses + self.payments

    @property
    def reserve_months(self) -> Decimal | None:
        outflow = self.outflow
        if self.reserve is None or outflow is None or outflow <= 0:
            return None
        return self.reserve / outflow

    @property
    def runway_months(self) -> Decimal | None:
        """На сколько месяцев хватит резерва, если продажи упадут на 30%."""
        outflow = self.outflow
        if self.reserve is None or outflow is None:
            return None
        burn = max(
            outflow - STRESS_REVENUE_KEPT * self.monthly_revenue,
            MIN_BURN_SHARE * self.monthly_revenue,
        )
        return max(MIN_RUNWAY, min(MAX_RUNWAY, self.reserve / burn))


def _money(facts: Mapping[FactCode, FactValue], code: FactCode) -> Decimal | None:
    value = facts.get(code)
    return Decimal(value) if isinstance(value, str) else None


def _whole(facts: Mapping[FactCode, FactValue], code: FactCode) -> int | None:
    value = facts.get(code)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _flag(facts: Mapping[FactCode, FactValue], code: FactCode) -> bool | None:
    value = facts.get(code)
    return value if isinstance(value, bool) else None


def _age_months(facts: Mapping[FactCode, FactValue], today: date) -> int | None:
    registered = facts.get(FactCode.REGISTRATION_DATE)
    if not isinstance(registered, str):
        return None
    return int(Decimal((today - date.fromisoformat(registered)).days) / DAYS_IN_MONTH)


def _payments(facts: Mapping[FactCode, FactValue]) -> Decimal:
    """Платежи по кредитам: данные БКИ надёжнее слов клиента."""
    bureau = _money(facts, FactCode.BUREAU_MONTHLY_PAYMENTS)
    declared = _money(facts, FactCode.DECLARED_MONTHLY_PAYMENTS)
    chosen = bureau if bureau is not None else declared
    return chosen if chosen is not None else Decimal(0)


def _derive(facts: Mapping[FactCode, FactValue], amount: Decimal, today: date) -> _Derived | None:
    yearly = _money(facts, FactCode.REVENUE_12M)
    if yearly is None or yearly <= 0:
        return None
    age = _age_months(facts, today)
    history = facts.get(FactCode.BUREAU_HISTORY)
    score = _whole(facts, FactCode.BUREAU_SCORE)
    return _Derived(
        monthly_revenue=yearly / MONTHS_IN_YEAR,
        age_months=age,
        is_new=None if age is None else age < NEW_BUSINESS_MONTHS,
        payments=_payments(facts),
        expenses=_money(facts, FactCode.MONTHLY_EXPENSES),
        reserve=_money(facts, FactCode.CASH_RESERVE),
        loans=_whole(facts, FactCode.ACTIVE_LOANS_COUNT),
        delinquencies=_whole(facts, FactCode.BUREAU_DELINQUENCIES_12M),
        bureau_score=None if history == HISTORY_NONE else score,
        tax_debt=_flag(facts, FactCode.HAS_TAX_DEBT),
        loan_to_revenue=amount / yearly,
        customer_share=_whole(facts, FactCode.LARGEST_CUSTOMER_SHARE),
        supplier_share=_whole(facts, FactCode.LARGEST_SUPPLIER_SHARE),
        import_share=_whole(facts, FactCode.IMPORT_COST_SHARE),
    )


def _number(value: Decimal | int | bool | None) -> float | None:  # noqa: FBT001 — значение признака
    return None if value is None else float(value)


def _vector(data: _Derived) -> tuple[float | None, ...]:
    expenses = data.expenses
    import_share = None if data.import_share is None else Decimal(data.import_share) / PERCENT
    values = (
        0 if data.is_new else data.age_months,
        data.monthly_revenue,
        None if expenses is None else expenses / data.monthly_revenue,
        data.debt_share,
        data.loans,
        data.delinquencies,
        data.bureau_score,
        data.tax_debt,
        data.loan_to_revenue,
        data.reserve_months,
        data.runway_months,
        import_share,
        data.is_new,
    )
    return tuple(_number(value) for value in values)


def build_features(
    facts: Mapping[FactCode, FactValue], amount: Decimal, today: date
) -> tuple[float | None, ...] | None:
    """Вектор признаков в порядке FEATURES; без выручки оценки нет."""
    data = _derive(facts, amount, today)
    return None if data is None else _vector(data)


def _walk(tree: Tree, values: Sequence[float | None]) -> float:
    """Обход дерева как в LightGBM: пропуск идёт по направлению, выученному при обучении."""
    node = tree
    while isinstance(node, Split):
        value = values[node.feature]
        if value is None and node.missing_type == MISSING_NAN:
            node = node.left if node.default_left else node.right
            continue
        number = 0.0 if value is None else value
        if node.missing_type == MISSING_ZERO and abs(number) <= ZERO_THRESHOLD:
            node = node.left if node.default_left else node.right
            continue
        node = node.left if number <= node.threshold else node.right
    return node


def predict(model: RiskModel, values: Sequence[float | None], target: str) -> float:
    score = sum(_walk(tree, values) for tree in model.trees[target])
    return 1 / (1 + math.exp(-max(-LOGIT_LIMIT, min(LOGIT_LIMIT, score))))


def _percent_text(share: Decimal) -> str:
    return f"{(share * PERCENT).quantize(Decimal(1), rounding=ROUND_HALF_UP)}%"


def _months_text(months: Decimal) -> str:
    return f"{months.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)} мес."


def _third_loan_flag(data: _Derived) -> RedFlag | None:
    small = data.is_new or data.monthly_revenue < SMALL_BUSINESS_REVENUE
    if data.loans is None or data.loans < BLOCKING_LOANS or not small:
        return None
    return RedFlag(
        code="third_loan_block",
        message="Третий кредит новому или малому бизнесу: автоодобрение не рекомендуется",
        observed=f"{data.loans} действующих кредита",
        threshold="2 и больше при новом бизнесе или выручке ниже 300 тыс. ₽ в месяц",
    )


def _debt_flag(data: _Derived) -> RedFlag | None:
    if data.debt_share < DEBT_LOAD_LIMIT:
        return None
    return RedFlag(
        code="debt_load_high",
        message="Платежи по долгам занимают не меньше половины выручки",
        observed=_percent_text(data.debt_share),
        threshold="50%",
    )


def _delinquency_flag(data: _Derived) -> RedFlag | None:
    if data.delinquencies is None or data.delinquencies < DELINQUENCY_LIMIT:
        return None
    return RedFlag(
        code="delinquencies",
        message="Две и больше просрочки за последние 12 месяцев",
        observed=str(data.delinquencies),
        threshold="2 за 12 месяцев",
    )


def _tax_flag(data: _Derived) -> RedFlag | None:
    if not data.tax_debt:
        return None
    return RedFlag(
        code="tax_debt",
        message="Заявлена задолженность по налогам, нужна проверка",
        observed="есть",
        threshold="любая задолженность",
    )


def _stress_flag(data: _Derived) -> RedFlag | None:
    runway = data.runway_months
    if runway is None or runway >= STRESS_RUNWAY_LIMIT:
        return None
    return RedFlag(
        code="stress_runway_short",
        message="При падении продаж на 30% резерва хватит меньше чем на 3 месяца",
        observed=_months_text(runway),
        threshold="3 мес.",
    )


def _share_flag(code: str, message: str, share: int | None, limit: int) -> RedFlag | None:
    if share is None or share < limit:
        return None
    return RedFlag(code=code, message=message, observed=f"{share}%", threshold=f"{limit}%")


def _red_flags(data: _Derived) -> tuple[RedFlag, ...]:
    found = (
        _third_loan_flag(data),
        _debt_flag(data),
        _delinquency_flag(data),
        _tax_flag(data),
        _stress_flag(data),
        _share_flag(
            "customer_concentration",
            "На крупнейшего клиента приходится половина выручки или больше",
            data.customer_share,
            CUSTOMER_SHARE_LIMIT,
        ),
        _share_flag(
            "supplier_concentration",
            "Один поставщик даёт 60% закупок или больше",
            data.supplier_share,
            SUPPLIER_SHARE_LIMIT,
        ),
        _share_flag(
            "import_exposure",
            "Высокая доля импортных затрат: проверьте, как бизнес переживёт рост курса",
            data.import_share,
            IMPORT_SHARE_LIMIT,
        ),
    )
    return tuple(flag for flag in found if flag is not None)


def _percent(probability: float) -> int:
    return max(0, min(100, round(probability * 100)))


def assess(
    model: RiskModel, facts: Mapping[FactCode, FactValue], amount: Decimal, today: date
) -> Assessment | None:
    """Вероятности и флаги по фактам заявки; None, если данных для оценки нет."""
    data = _derive(facts, amount, today)
    if data is None:
        return None
    values = _vector(data)
    approval = _percent(predict(model, values, APPROVED))
    flags = _red_flags(data)
    blocked = any(flag.code == "third_loan_block" for flag in flags)
    return Assessment(
        model_version=model.version,
        approval=approval,
        repayment=_percent(predict(model, values, REPAID)),
        approval_with_rule=0 if blocked else approval,
        rule_blocks_auto=blocked,
        flags=flags,
    )
