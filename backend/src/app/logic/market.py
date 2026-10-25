"""Программы других банков: реальные условия из открытых источников, оформление смоделировано.

Каждая программа превращается в продукт каталога (`catalog/market.py`), и дальше проходит тот же
конвейер, что и свои продукты: подбор, кредитный лимит, заявка, решение, договор, подписание.
Здесь данные программы и «корзина»: кредиты всех банков в одном списке, подходящие первыми.
"""

from datetime import date
from decimal import Decimal

from app.domain.base import value_object
from app.domain.credit import OfferVerdict, Suitable, Unsuitable
from app.domain.money import Money, TermMonths
from app.logic.offers import OfferSort, suitable_key


@value_object
class MarketOffer:
    bank: str
    title: str
    min_amount: Money
    max_amount: Money
    min_term: TermMonths
    max_term: TermMonths
    rate_from: Decimal
    source_url: str
    checked_on: date
    note: str = ""


@value_object
class BasketView:
    """Все кредиты всех банков в одной ленте: сначала подходящие, затем неподходящие."""

    fitting: tuple[Suitable, ...]
    others: tuple[Unsuitable, ...]

    @property
    def feed(self) -> tuple[OfferVerdict, ...]:
        return (*self.fitting, *self.others)


def basket_view(
    verdicts: tuple[OfferVerdict, ...], sort: OfferSort = OfferSort.CATALOG
) -> BasketView:
    """Подходящие идут по ставке, сумме или платежу (по умолчанию дешёвые платежи первыми)."""
    fitting = [v for v in verdicts if isinstance(v, Suitable)]
    others = tuple(v for v in verdicts if isinstance(v, Unsuitable))
    fitting.sort(key=lambda verdict: suitable_key(verdict, sort))
    return BasketView(fitting=tuple(fitting), others=others)
