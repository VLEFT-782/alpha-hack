from app.domain.base import value_object


@value_object
class NoAccess:
    """Пользователь не состоит в компании или компании нет: детали не раскрываются."""


@value_object
class Saved:
    """Данные записаны."""


@value_object
class NotReady:
    """Шаг пока выполнить нельзя; reason объясняет клиенту, чего не хватает."""

    reason: str


@value_object
class Forbidden:
    """Действие не разрешено роли пользователя (REQ-QLT-011)."""


@value_object
class Refused:
    """Действие сейчас невозможно; reason объясняет почему."""

    reason: str
