from datetime import date, datetime, timedelta
from typing import Protocol
from uuid import UUID

from app.domain.base import value_object
from app.domain.facts import SourceKind
from app.domain.identity import Inn
from app.domain.money import Money
from app.domain.system import Faults, SourceCalls


class SourceUnavailableError(Exception):
    """Внешний источник не ответил или ответил ошибкой: запрос нужно повторить позже."""


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdSource(Protocol):
    def new_id(self) -> UUID: ...

    def new_token(self) -> str: ...


class PasswordHasher(Protocol):
    def hash(self, password: str) -> str: ...

    def verify(self, password: str, hashed: str) -> bool: ...


@value_object
class RegistryRecord:
    legal_name: str
    status: str
    registration_date: date
    main_okved: str
    city: str
    head_name: str


@value_object
class RegistryFound:
    record: RegistryRecord
    raw: str


@value_object
class RegistryNotFound:
    raw: str


type RegistryReply = RegistryFound | RegistryNotFound


@value_object
class BureauRecord:
    score: int
    delinquencies_12m: int
    monthly_payments: Money
    debt_balance: Money


@value_object
class BureauFound:
    record: BureauRecord
    raw: str


@value_object
class BureauNoHistory:
    raw: str


type BureauReply = BureauFound | BureauNoHistory


class RegistrySource(Protocol):
    def fetch(self, inn: Inn) -> RegistryReply: ...


class BureauSource(Protocol):
    def fetch(self, inn: Inn) -> BureauReply: ...


class SourceMonitor(Protocol):
    """Учёт ответов внешних источников для страницы системы и `/status`."""

    def record(self, source: SourceKind, at: datetime, *, ok: bool) -> None: ...

    def calls(self, since: datetime) -> tuple[SourceCalls, ...]: ...


class FaultControl(Protocol):
    """Сбои смоделированных источников в режиме показа."""

    def get(self) -> Faults: ...

    def set(self, faults: Faults) -> None: ...


class PresenceTracker(Protocol):
    """Кто из сотрудников поддержки сейчас на связи: считаются недавние обращения к серверу."""

    def touch(self, user_id: UUID, now: datetime) -> None: ...

    def online(self, now: datetime, window: timedelta) -> int: ...


class RateLimiter(Protocol):
    """Ограничение частоты действий: скользящее окно на ключ (пользователь и действие)."""

    def hit(self, key: str, limit: int, now: datetime) -> int | None:
        """Учитывает действие; возвращает через сколько секунд повторить, если лимит превышен."""
        ...
