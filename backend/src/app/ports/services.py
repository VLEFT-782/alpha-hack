import re
from datetime import date, datetime, timedelta
from typing import Final, Protocol
from uuid import UUID

from app.domain.base import require, value_object
from app.domain.credit import Product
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


AI_TASK_PATTERN: Final = re.compile(r"[A-Za-z0-9-]+")
AI_TASK_ERROR: Final = "Код задачи ИИ: латиница, цифры и дефис"


class AiUnavailableError(Exception):
    """Модель ИИ выключена, не ответила или ответила не по протоколу: сценарий идёт без неё."""


@value_object
class AiRequest:
    """Запрос к модели ИИ. По коду задачи в журнале видно, какой сценарий спрашивал."""

    task: str
    instruction: str
    text: str
    choices: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require(AI_TASK_PATTERN.fullmatch(self.task) is not None, AI_TASK_ERROR)


@value_object
class AiAnswer:
    text: str
    choice: str | None
    model: str


class AiModel(Protocol):
    """Точка подключения любой модели ИИ (ADR-0021). Сейчас ни один сценарий её не вызывает."""

    @property
    def model(self) -> str | None:
        """Имя настроенной модели; None, если модуль выключен."""
        ...

    def ask(self, request: AiRequest) -> AiAnswer:
        """Ответ модели; при любой недоступности `AiUnavailableError`."""
        ...


@value_object
class MarketInfo:
    """Откуда данные других банков: живые обновляются, иначе снимок из репозитория."""

    live: bool
    updated_at: datetime | None


class MarketCatalog(Protocol):
    def products(self) -> tuple[Product, ...]: ...

    def info(self) -> MarketInfo: ...
