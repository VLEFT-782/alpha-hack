"""Состояние системы: сердцебиение фоновой работы, компоненты, сбои режима показа (ADR-0020)."""

from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.base import require, value_object
from app.domain.facts import SourceKind


class Health(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"


HEALTH_ORDER = (Health.OK, Health.DEGRADED, Health.DOWN)


def worst(statuses: tuple[Health, ...]) -> Health:
    """Общее состояние: худшее из состояний компонентов."""
    return max(statuses, key=HEALTH_ORDER.index, default=Health.OK)


@value_object
class Component:
    name: str
    title: str
    health: Health
    detail: str
    last_ok_at: datetime | None = None


@value_object
class Heartbeat:
    """Последний такт фоновой работы, записанный в базу."""

    name: str
    started_at: datetime
    last_tick_at: datetime
    ticks: int
    paused: bool = False
    last_error: str | None = None
    last_error_at: datetime | None = None

    def __post_init__(self) -> None:
        require(self.ticks >= 0, "Число тактов не может быть отрицательным")
        require(self.last_tick_at.tzinfo is not None, "Время такта с часовым поясом")


class FaultMode(StrEnum):
    """Сбой смоделированного источника в режиме показа."""

    OK = "ok"
    DOWN = "down"
    SLOW = "slow"


@value_object
class Faults:
    registry: FaultMode = FaultMode.OK
    bureau: FaultMode = FaultMode.OK

    def of(self, source: SourceKind) -> FaultMode:
        return self.registry if source is SourceKind.REGISTRY else self.bureau


@value_object
class QueueStat:
    """Запросы к источнику, ждущие выполнения."""

    source: SourceKind
    depth: int
    oldest_created_at: datetime | None


@value_object
class SourceCalls:
    """Как источник отвечал в окне наблюдения (по данным процесса)."""

    source: SourceKind
    successes: int = 0
    failures: int = 0
    last_success_at: datetime | None = None
    last_failure_at: datetime | None = None


@value_object
class OpsConfig:
    """Пороги наблюдаемости и режим показа; рабочие гипотезы прототипа (ADR-0020)."""

    heartbeat_stale: timedelta = timedelta(seconds=10)
    stuck_processing: timedelta = timedelta(minutes=5)
    stuck_signed: timedelta = timedelta(minutes=2)
    review_sla: timedelta = timedelta(minutes=30)
    source_window: timedelta = timedelta(minutes=5)
    queue_slow: timedelta = timedelta(seconds=60)
    queue_stuck: timedelta = timedelta(minutes=5)
    submissions_per_minute: int = 10
    messages_per_minute: int = 30
    requests_per_minute: int = 1200
    login_per_minute: int = 20
    register_per_minute: int = 5
    lookup_per_minute: int = 15
    support_presence: timedelta = timedelta(minutes=2)
    demo_tools: bool = False

    def __post_init__(self) -> None:
        require(self.submissions_per_minute > 0, "Лимит подач положителен")
        require(self.messages_per_minute > 0, "Лимит сообщений положителен")
        require(self.requests_per_minute > 0, "Общий лимит запросов положителен")
        require(self.login_per_minute > 0, "Лимит входов положителен")
        require(self.register_per_minute > 0, "Лимит регистраций положителен")
        require(self.lookup_per_minute > 0, "Лимит запросов по ИНН и выписке положителен")
