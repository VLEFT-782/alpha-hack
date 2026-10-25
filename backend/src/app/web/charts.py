from decimal import Decimal

from app.domain.base import value_object
from app.domain.credit import Suitable
from app.logic.repayment import Repayment, RepaymentMonth, repayment_plan

CHART_WIDTH = 640
CHART_HEIGHT = 200
BAR_FILL = 0.72
PERCENT = Decimal(100)


@value_object
class Column:
    """Столбик месяца: проценты сверху, основной долг снизу; координаты в единицах рисунка."""

    month: RepaymentMonth
    x: float
    width: float
    principal_y: float
    principal_height: float
    interest_y: float
    interest_height: float


@value_object
class RepaymentChart:
    """Всё для блока «Переплата и график платежей»: итоги, доли и готовая геометрия рисунков."""

    plan: Repayment
    principal_share: int
    interest_share: int
    overpayment_share: Decimal
    columns: tuple[Column, ...]
    balance_line: str
    balance_area: str
    peak: Decimal
    width: int = CHART_WIDTH
    height: int = CHART_HEIGHT


def _point(x: float, y: float) -> str:
    return f"{x:.1f},{y:.1f}"


def _columns(plan: Repayment) -> tuple[Column, ...]:
    peak = max((month.payment for month in plan.months), default=Decimal(1)) or Decimal(1)
    slot = CHART_WIDTH / len(plan.months)
    width = slot * BAR_FILL
    columns: list[Column] = []
    for index, month in enumerate(plan.months):
        principal_height = float(month.principal / peak) * CHART_HEIGHT
        interest_height = float(month.interest / peak) * CHART_HEIGHT
        columns.append(
            Column(
                month=month,
                x=index * slot + (slot - width) / 2,
                width=width,
                principal_y=CHART_HEIGHT - principal_height,
                principal_height=principal_height,
                interest_y=CHART_HEIGHT - principal_height - interest_height,
                interest_height=interest_height,
            )
        )
    return tuple(columns)


def _balance(offer: Suitable, plan: Repayment) -> tuple[str, str]:
    """Линия остатка долга от суммы кредита до нуля и закрашенная область под ней."""
    amount = offer.amount.amount
    steps = len(plan.months)
    balances = [amount, *(month.balance for month in plan.months)]
    points = [
        _point(index / steps * CHART_WIDTH, CHART_HEIGHT - float(balance / amount) * CHART_HEIGHT)
        for index, balance in enumerate(balances)
    ]
    line = " ".join(points)
    area = f"{_point(0, CHART_HEIGHT)} {line} {_point(CHART_WIDTH, CHART_HEIGHT)}"
    return line, area


def build_chart(offer: Suitable) -> RepaymentChart:
    plan = repayment_plan(offer)
    amount = offer.amount.amount
    interest_share = round(plan.overpayment.amount / plan.total.amount * PERCENT)
    line, area = _balance(offer, plan)
    return RepaymentChart(
        plan=plan,
        principal_share=int(PERCENT) - interest_share,
        interest_share=interest_share,
        overpayment_share=(plan.overpayment.amount / amount * PERCENT).quantize(Decimal("0.1")),
        columns=_columns(plan),
        balance_line=line,
        balance_area=area,
        peak=max((month.payment for month in plan.months), default=Decimal(0)),
    )
