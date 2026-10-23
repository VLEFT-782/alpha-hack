"""Состояние системы для сотрудников: компоненты, очереди, целостность журнала, сбои показа.

Устройство и пороги: docs/architecture/observability.md, решение: ADR-0020.
"""

from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.application.audit import SYSTEM, AuditDraft, actor_of, write_audit
from app.application.demo import ensure_demo_users
from app.application.results import Forbidden, NoAccess, Refused
from app.application.runtime import WORKER_NAME, Runtime
from app.domain.audit import (
    GENESIS_HASH,
    AuditAction,
    AuditEvent,
    ChainBroken,
    ChainCheck,
    ChainIntact,
    first_break,
)
from app.domain.base import value_object
from app.domain.credit import ApplicationStatus
from app.domain.dossier import RequestStatus, SourceRequest, User, UserRole
from app.domain.facts import SourceKind
from app.domain.system import (
    Component,
    FaultMode,
    Faults,
    Health,
    Heartbeat,
    QueueStat,
    SourceCalls,
    worst,
)

CHAIN_PAGE = 500
SOURCE_TITLES = {SourceKind.REGISTRY: "Реестр", SourceKind.BUREAU: "БКИ"}
SOURCE_NAMES = {SourceKind.REGISTRY: "registry", SourceKind.BUREAU: "bureau"}
FAULT_TITLES = {FaultMode.OK: "работает", FaultMode.DOWN: "недоступен", FaultMode.SLOW: "медленный"}
PAUSED_DETAIL = "пауза режима показа"


@value_object
class SystemState:
    overall: Health
    components: tuple[Component, ...]
    queues: tuple[QueueStat, ...]
    applications: tuple[tuple[str, int], ...]
    review_waiting_seconds: int | None
    review_overdue: bool
    faults: Faults | None
    worker_paused: bool
    ai_model: str | None = None


def _age(now: datetime, moment: datetime | None) -> timedelta | None:
    return None if moment is None else now - moment


def _database_and_worker(rt: Runtime, now: datetime) -> tuple[Component, Component]:
    try:
        with rt.storage.transaction() as repos:
            beat = repos.heartbeats.find(WORKER_NAME)
    except Exception:  # noqa: BLE001 — сбой базы это и есть состояние, которое нужно показать
        down = Component(
            name="database", title="База данных", health=Health.DOWN, detail="база не отвечает"
        )
        unknown = Component(
            name="worker",
            title="Фоновая работа",
            health=Health.DOWN,
            detail="нет сведений: база не отвечает",
        )
        return down, unknown
    database = Component(
        name="database", title="База данных", health=Health.OK, detail="отвечает", last_ok_at=now
    )
    return database, _worker_component(rt, now, beat)


def _worker_component(rt: Runtime, now: datetime, beat: Heartbeat | None) -> Component:
    title = "Фоновая работа"
    if beat is None:
        return Component(name="worker", title=title, health=Health.DOWN, detail="такты не отмечены")
    age = now - beat.last_tick_at
    seconds = int(age.total_seconds())
    if age > rt.ops.heartbeat_stale:
        health, detail = Health.DOWN, f"последний такт {seconds} с назад"
    elif beat.paused:
        health, detail = Health.DEGRADED, PAUSED_DETAIL
    else:
        health, detail = Health.OK, f"такт {seconds} с назад"
    return Component(
        name="worker", title=title, health=health, detail=detail, last_ok_at=beat.last_tick_at
    )


def _source_health(rt: Runtime, now: datetime, calls: SourceCalls) -> tuple[Health, str]:
    """Статус источника по ответам за окно наблюдения (таблица в observability.md)."""
    failed_at, ok_at = calls.last_failure_at, calls.last_success_at
    if failed_at is None:
        return Health.OK, "отвечает" if calls.successes else "обращений не было"
    recovered = ok_at is not None and ok_at > failed_at
    if recovered:
        quiet = now - failed_at > rt.ops.queue_slow
        return (
            (Health.OK, "отвечает") if quiet else (Health.DEGRADED, "восстанавливается после сбоя")
        )
    if calls.successes == 0:
        return Health.DOWN, "источник недоступен"
    return Health.DEGRADED, "были неудачные обращения"


def _source_component(
    rt: Runtime, now: datetime, source: SourceKind, faults: Faults | None
) -> Component:
    name, title = SOURCE_NAMES[source], SOURCE_TITLES[source]
    if faults is not None and faults.of(source) is not FaultMode.OK:
        detail = f"сбой режима показа: {FAULT_TITLES[faults.of(source)]}"
        return Component(name=name, title=title, health=Health.DOWN, detail=detail)
    if rt.monitor is None:
        return Component(name=name, title=title, health=Health.OK, detail="учёт ответов не ведётся")
    calls = {c.source: c for c in rt.monitor.calls(now - rt.ops.source_window)}[source]
    health, detail = _source_health(rt, now, calls)
    return Component(
        name=name, title=title, health=health, detail=detail, last_ok_at=calls.last_success_at
    )


def _queue_component(rt: Runtime, now: datetime, queues: tuple[QueueStat, ...]) -> Component:
    ages = [_age(now, q.oldest_created_at) for q in queues]
    oldest = max((a for a in ages if a is not None), default=None)
    depth = sum(q.depth for q in queues)
    title = "Очередь запросов к источникам"
    if oldest is None:
        return Component(
            name="queue", title=title, health=Health.OK, detail="пуста", last_ok_at=now
        )
    seconds = int(oldest.total_seconds())
    detail = f"ждёт {depth}, самый старый {seconds} с"
    if oldest > rt.ops.queue_stuck:
        return Component(name="queue", title=title, health=Health.DOWN, detail=detail)
    if oldest > rt.ops.queue_slow:
        return Component(name="queue", title=title, health=Health.DEGRADED, detail=detail)
    return Component(name="queue", title=title, health=Health.OK, detail=detail, last_ok_at=now)


def _watchdog_component(rt: Runtime, now: datetime) -> Component:
    title = "Сторож зависших заявок"
    with rt.storage.transaction() as repos:
        processing = repos.monitor.count_stuck(
            ApplicationStatus.IN_PROCESSING, now - rt.ops.stuck_processing
        )
        signed = repos.monitor.count_stuck(ApplicationStatus.SIGNED, now - rt.ops.stuck_signed)
    if signed:
        detail = f"подписанных заявок без выдачи: {signed}"
        return Component(name="watchdog", title=title, health=Health.DEGRADED, detail=detail)
    if processing:
        detail = f"заявок «В обработке» дольше порога: {processing}"
        return Component(name="watchdog", title=title, health=Health.DEGRADED, detail=detail)
    return Component(
        name="watchdog", title=title, health=Health.OK, detail="зависших заявок нет", last_ok_at=now
    )


def _current_faults(rt: Runtime) -> Faults | None:
    if rt.faults is None or not rt.ops.demo_tools:
        return None
    try:
        return rt.faults.get()
    except Exception:  # noqa: BLE001 — недоступное управление моками не должно ломать страницу
        return None


def _queues_and_review(
    rt: Runtime, now: datetime
) -> tuple[tuple[QueueStat, ...], tuple[tuple[str, int], ...], int | None]:
    with rt.storage.transaction() as repos:
        queues = repos.monitor.source_queues()
        applications = repos.monitor.applications_by_status()
        oldest = repos.monitor.oldest_waiting_review()
    waiting = None if oldest is None else int((now - oldest).total_seconds())
    return queues, applications, waiting


def _ai_model(rt: Runtime) -> str | None:
    """Модель ИИ по настройке: связь не проверяется, в общее состояние не входит."""
    return rt.ai.model if rt.ai is not None else None


def system_state(rt: Runtime) -> SystemState:
    """Сводка для страницы системы и `/status`: у каждого компонента статус и причина."""
    now = rt.clock.now()
    faults = _current_faults(rt)
    database, worker = _database_and_worker(rt, now)
    if database.health is Health.DOWN:
        return SystemState(
            overall=Health.DOWN,
            components=(database, worker),
            queues=(),
            applications=(),
            review_waiting_seconds=None,
            review_overdue=False,
            faults=faults,
            worker_paused=False,
            ai_model=_ai_model(rt),
        )
    queues, applications, waiting = _queues_and_review(rt, now)
    components = (
        database,
        worker,
        _source_component(rt, now, SourceKind.REGISTRY, faults),
        _source_component(rt, now, SourceKind.BUREAU, faults),
        _queue_component(rt, now, queues),
        _watchdog_component(rt, now),
    )
    sla = rt.ops.review_sla.total_seconds()
    return SystemState(
        overall=worst(tuple(c.health for c in components)),
        components=components,
        queues=queues,
        applications=applications,
        review_waiting_seconds=waiting,
        review_overdue=waiting is not None and waiting > sla,
        faults=faults,
        worker_paused=worker.detail == PAUSED_DETAIL,
        ai_model=_ai_model(rt),
    )


def check_audit_chain(rt: Runtime) -> ChainCheck:
    """Проходит журнал по порядку и пересчитывает хэши: цел или где первый разрыв."""
    after, checked, prev = 0, 0, GENESIS_HASH
    while True:
        with rt.storage.transaction() as repos:
            page = repos.audit.list_chain(after, CHAIN_PAGE)
        if not page:
            return ChainIntact(checked=checked)
        broken = first_break(page, prev)
        if broken is not None:
            return ChainBroken(checked=checked, seq=broken.seq, event_id=broken.event.id)
        checked += len(page)
        after, prev = page[-1].seq, page[-1].hash


def _may_use_demo_tools(rt: Runtime, user: User) -> bool:
    return rt.ops.demo_tools and user.role is UserRole.CREDIT_OFFICER


def set_source_fault(
    rt: Runtime, officer: User, source: SourceKind, mode: FaultMode
) -> Forbidden | Refused | Faults:
    """Режим показа: сломать смоделированный источник или вернуть его (ADR-0020)."""
    if not _may_use_demo_tools(rt, officer):
        return Forbidden()
    if rt.faults is None:
        return Refused(reason="Управление сбоями недоступно")
    current = rt.faults.get()
    changed = (
        Faults(registry=mode, bureau=current.bureau)
        if source is SourceKind.REGISTRY
        else Faults(registry=current.registry, bureau=mode)
    )
    rt.faults.set(changed)
    summary = f"Сбой источника «{SOURCE_TITLES[source]}»: {FAULT_TITLES[mode]}"
    with rt.storage.transaction() as repos:
        write_audit(
            repos,
            rt.ids,
            rt.clock.now(),
            actor_of(officer),
            AuditDraft(action=AuditAction.DEMO_FAULT_CHANGED, summary=summary),
        )
    return changed


def set_worker_paused(rt: Runtime, officer: User, *, paused: bool) -> Forbidden | Refused | None:
    if not _may_use_demo_tools(rt, officer):
        return Forbidden()
    with rt.storage.transaction() as repos:
        if repos.heartbeats.find(WORKER_NAME) is None:
            return Refused(reason="Фоновая работа ещё не запущена")
        repos.heartbeats.set_paused(WORKER_NAME, paused)
        summary = "Фоновая работа приостановлена" if paused else "Фоновая работа возобновлена"
        write_audit(
            repos,
            rt.ids,
            rt.clock.now(),
            actor_of(officer),
            AuditDraft(action=AuditAction.DEMO_FAULT_CHANGED, summary=summary),
        )
    return None


def reset_demo(rt: Runtime, officer: User) -> Forbidden | Refused | None:
    """Сброс демонстрации: единственное исключение из «журнал только дополняется» (ADR-0020)."""
    if not _may_use_demo_tools(rt, officer):
        return Forbidden()
    with rt.storage.transaction() as repos:
        removed = sum(count for _, count in repos.monitor.audit_by_action())
        anchor = repos.audit.last_hash() or GENESIS_HASH
    if rt.faults is not None:
        rt.faults.set(Faults())
    rt.storage.wipe()
    ensure_demo_users(rt)
    reason = f"Удалено записей журнала: {removed}. Хэш последней удалённой записи: {anchor}"
    with rt.storage.transaction() as repos:
        draft = AuditDraft(
            action=AuditAction.DEMO_RESET, summary="Демонстрация сброшена", reason=reason
        )
        write_audit(repos, rt.ids, rt.clock.now(), SYSTEM, draft)
    return None


@value_object
class RequestTrace:
    """Что известно о запросе с этим номером: аудит в пределах роли и признак скрытых записей."""

    request_id: str
    events: tuple[AuditEvent, ...]
    hidden: int


def lookup_request(rt: Runtime, staff: User, request_id: str) -> Forbidden | RequestTrace:
    """Поиск по номеру запроса: поддержка видит только обращения и исправления ФИО."""
    if not staff.is_staff:
        return Forbidden()
    with rt.storage.transaction() as repos:
        found = repos.audit.list_for_request(request_id)
    if staff.role is UserRole.CREDIT_OFFICER:
        visible = tuple(e for e in found if e.application_id is not None or e.ticket_id is None)
    else:
        visible = tuple(
            e for e in found if e.ticket_id is not None or e.action is AuditAction.NAME_CORRECTED
        )
    return RequestTrace(request_id=request_id, events=visible, hidden=len(found) - len(visible))


class TraceKind(StrEnum):
    AUDIT = "audit"
    SOURCE = "source"


@value_object
class TraceItem:
    """Одна строка временной шкалы заявки."""

    at: datetime
    kind: TraceKind
    title: str
    detail: str
    request_id: str | None = None
    transition: str | None = None
    rules_version: str | None = None


REQUEST_STATUS_TEXT = {
    RequestStatus.PENDING: "ожидает выполнения",
    RequestStatus.RETRYING: "повтор после сбоя",
    RequestStatus.DONE: "получен",
    RequestStatus.NOT_FOUND: "не найдено",
}


def _audit_item(event: AuditEvent) -> TraceItem:
    transition = None
    if event.from_status and event.to_status:
        transition = f"{event.from_status} → {event.to_status}"
    return TraceItem(
        at=event.at,
        kind=TraceKind.AUDIT,
        title=event.summary,
        detail=event.reason or "",
        request_id=event.request_id,
        transition=transition,
        rules_version=event.rules_version,
    )


def _source_item(request: SourceRequest) -> TraceItem:
    title = f"{SOURCE_TITLES[request.source]}: {REQUEST_STATUS_TEXT[request.status]}"
    detail = f"попыток: {request.attempts}"
    if request.last_error:
        detail = f"{detail}; {request.last_error}"
    return TraceItem(at=request.created_at, kind=TraceKind.SOURCE, title=title, detail=detail)


def application_trace(
    rt: Runtime, officer: User, application_id: UUID
) -> Forbidden | NoAccess | tuple[TraceItem, ...]:
    """Путь заявки: аудит и запросы к источникам по компании на одной временной шкале."""
    if officer.role is not UserRole.CREDIT_OFFICER:
        return Forbidden()
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None:
            return NoAccess()
        events = repos.audit.list_for_application(application_id)
        requests = repos.requests.list_for_company(application.company_id)
    items = [_audit_item(e) for e in events] + [_source_item(r) for r in requests]
    return tuple(sorted(items, key=lambda item: item.at))
