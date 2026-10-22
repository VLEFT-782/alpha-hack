from dataclasses import dataclass
from typing import dataclass_transform


class InvariantError(ValueError):
    """Объект нельзя создать в указанном состоянии."""


def require(condition: bool, message: str) -> None:  # noqa: FBT001 — единый контракт инварианта из норм проекта.
    if not condition:
        raise InvariantError(message)


@dataclass_transform(frozen_default=True, kw_only_default=True)
def value_object[T](cls: type[T]) -> type[T]:
    return dataclass(frozen=True, slots=True, kw_only=True)(cls)
