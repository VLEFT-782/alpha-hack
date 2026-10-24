"""Ход заявки для клиента: живой статус, история, отметка обновлений (проводник, разделы 3–5)."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from types import MappingProxyType
from uuid import UUID

from app.application.audit import AuditDraft, actor_of, write_audit
from app.application.queries import list_applications
from app.application.review import QUEUE_LIMIT
from app.application.runtime import Runtime
from app.domain.audit import (
    OFFICER_DECISIONS,
    AuditAction,
    AuditEvent,
    Decider,
    decided_by,
    last_decision,
)
from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import User

VIEW_RECORD_INTERVAL = timedelta(minutes=15)
VIEWED_SUMMARY = "Открыта карточка заявки"
HANDED_TEXT = "Заявка передана на рассмотрение"

# Закрытый список: только эти действия попадают в историю клиента, и текст берётся отсюда,
# а не из записи аудита, чтобы внутренние причины банка не просочились.
HISTORY_TEXT: Mapping[AuditAction, str] = MappingProxyType(
    {
        AuditAction.APPLICATION_SUBMITTED: "Заявка подана",
        AuditAction.SENT_TO_REVIEW: HANDED_TEXT,
        AuditAction.STUCK_HANDED_OVER: HANDED_TEXT,
        AuditAction.APPROVED: "Решение специалиста банка: заявка одобрена",
        AuditAction.REJECTED: "Решение специалиста банка: отказ",
        AuditAction.COUNTER_OFFERED: "Специалист банка предложил другие условия",
        AuditAction.COUNTER_ACCEPTED: "Вы приняли другие условия",
        AuditAction.WITHDRAWN: "Вы отозвали заявку или отказались от условий",
        AuditAction.SIGNED: "Договор подписан",
        AuditAction.DISBURSED: "Средства перечислены",
        AuditAction.APPLICATION_VIEWED: "Сотрудник банка открыл заявку",
    }
)
AUTO_TEXT: Mapping[str, str] = MappingProxyType(
    {
        ApplicationStatus.APPROVED.value: "Автоматическое решение: заявка одобрена",
        ApplicationStatus.REJECTED.value: "Автоматическое решение: отказ",
        ApplicationStatus.MANUAL_REVIEW.value: HANDED_TEXT,
    }
)
AUTO_DECIDED = frozenset({ApplicationStatus.APPROVED, ApplicationStatus.REJECTED})
DECIDED_STATUSES = frozenset(
    {
        ApplicationStatus.APPROVED,
        ApplicationStatus.REJECTED,
        ApplicationStatus.COUNTER_OFFER,
        ApplicationStatus.SIGNED,
        ApplicationStatus.DISBURSED,
    }
)


@value_object
class HistoryEntry:
    at: datetime
    text: str
    detail: str | None = None


@value_object
class LiveStatus:
    """Что клиент видит о живом состоянии: времена, место в очереди, кто решил."""

    changed_at: datetime
    refreshed_at: datetime
    ahead: int | None
    with_specialist: bool
    decided_by: Decider | None


@value_object
class ClientProgress:
    history: tuple[HistoryEntry, ...]
    live: LiveStatus


def _entry(event: AuditEvent) -> HistoryEntry | None:
    if event.action is AuditAction.AUTO_DECISION:
        text = AUTO_TEXT.get(event.to_status or "")
        return HistoryEntry(at=event.at, text=text) if text else None
    text = HISTORY_TEXT.get(event.action)
    if text is None:
        return None
    detail = event.reason if event.action in OFFICER_DECISIONS else None
    return HistoryEntry(at=event.at, text=text, detail=detail)


def _with_note(entry: HistoryEntry, application: Application) -> HistoryEntry:
    """У действующего автоматического решения основание — пояснение, которое клиент и так видит
    в статусе; причины банка из записи аудита сюда не попадают."""
    automatic = entry.text in AUTO_TEXT.values() and entry.text != HANDED_TEXT
    if automatic and entry.detail is None and application.status in AUTO_DECIDED:
        return replace(entry, detail=application.client_note)
    return entry


def _decider(events: tuple[AuditEvent, ...]) -> Decider | None:
    event = last_decision(events)
    return decided_by(event) if event is not None else None


def _changed_at(application: Application, events: tuple[AuditEvent, ...]) -> datetime:
    moved = [e.at for e in events if e.to_status == application.status.value]
    return moved[-1] if moved else application.created_at


def _ahead(repos_applications: tuple[Application, ...], application: Application) -> int | None:
    if application.status is not ApplicationStatus.MANUAL_REVIEW or application.assignee_id:
        return None
    return sum(
        1
        for other in repos_applications
        if other.assignee_id is None
        and other.id != application.id
        and other.created_at < application.created_at
    )


def client_progress(rt: Runtime, application: Application) -> ClientProgress:
    with rt.storage.transaction() as repos:
        events = repos.audit.list_for_application(application.id)
        queue = repos.applications.list_by_status((ApplicationStatus.MANUAL_REVIEW,), QUEUE_LIMIT)
    entries = (_entry(event) for event in events)
    decided = _decider(events) if application.status in DECIDED_STATUSES else None
    live = LiveStatus(
        changed_at=_changed_at(application, events),
        refreshed_at=rt.clock.now(),
        ahead=_ahead(queue, application),
        with_specialist=(
            application.status is ApplicationStatus.MANUAL_REVIEW
            and application.assignee_id is not None
        ),
        decided_by=decided,
    )
    history = tuple(_with_note(e, application) for e in entries if e is not None)
    return ClientProgress(history=history, live=live)


def mark_seen(rt: Runtime, user: User, application: Application) -> None:
    """Клиент открыл заявку: отметка обновлений по ней гаснет."""
    with rt.storage.transaction() as repos:
        repos.seen.mark(user.id, application.id, application.status.value, rt.clock.now())


def updated_applications(rt: Runtime, user: User) -> frozenset[UUID]:
    """Заявки клиента, сменившие статус после того, как он открывал их в последний раз."""
    summaries = list_applications(rt, user)
    with rt.storage.transaction() as repos:
        seen = dict(repos.seen.statuses_for(user.id))
    return frozenset(
        summary.application.id
        for summary in summaries
        if summary.application.id in seen
        and seen[summary.application.id] != summary.application.status.value
    )


def count_updates(rt: Runtime, user: User) -> int:
    """Сколько заявок клиента обновилось с последнего открытия."""
    return len(updated_applications(rt, user))


def record_view(rt: Runtime, officer: User, application_id: UUID) -> None:
    """Специалист открыл карточку: запись в журнале не чаще раза в 15 минут на пару."""
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None:
            return
        since = now - VIEW_RECORD_INTERVAL
        if repos.audit.has_since(application_id, officer.id, AuditAction.APPLICATION_VIEWED, since):
            return
        draft = AuditDraft(
            action=AuditAction.APPLICATION_VIEWED,
            summary=VIEWED_SUMMARY,
            application_id=application_id,
            company_id=application.company_id,
        )
        write_audit(repos, rt.ids, now, actor_of(officer), draft)
