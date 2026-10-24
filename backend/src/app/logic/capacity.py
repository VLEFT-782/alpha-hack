"""Кредитный лимит компании: у надёжной компании он велик, у ненадёжной мал (ADR-0026).

Каждый продукт занимает часть лимита своим весом; отказанные и отозванные заявки лимит освобождают.
"""

from collections.abc import Iterable

from app.domain.base import value_object
from app.domain.credit import ApplicationStatus, Product

# (минимальная оценка риска, лимит); ниже последней ступени лимит нулевой.
CAPACITY_TIERS = ((85, 10), (70, 6), (55, 4), (40, 2), (30, 1))
RELEASING_STATUSES = frozenset({ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN})
DEFAULT_WEIGHT = 1


@value_object
class CapacityUse:
    capacity: int
    used: int

    @property
    def free(self) -> int:
        return max(0, self.capacity - self.used)


def credit_capacity(points: int) -> int:
    return next((capacity for minimum, capacity in CAPACITY_TIERS if points >= minimum), 0)


def used_weight(
    applications: Iterable[tuple[str, ApplicationStatus]], products: tuple[Product, ...]
) -> int:
    """Вес заявок, которые занимают лимит: всё, кроме отказанных и отозванных."""
    weights = {product.code: product.weight for product in products}
    return sum(
        weights.get(code, DEFAULT_WEIGHT)
        for code, status in applications
        if status not in RELEASING_STATUSES
    )


def capacity_reason(product: Product, use: CapacityUse) -> str | None:
    if use.capacity == 0:
        return "При текущей оценке риска новые кредиты недоступны"
    if product.weight > use.free:
        return (
            f"Кредитный лимит компании исчерпан: свободно {use.free} из {use.capacity}, "
            f"этому продукту нужно {product.weight}. Лимит освободится после отказа, отзыва заявки"
            " или погашения"
        )
    return None
