"""Система насквозь: docs/features/system-observability/spec.md (ADR-0020).

REQ-QLT-016, REQ-QLT-015, REQ-QLT-012, REQ-FUN-020, REQ-DMO-005.
"""

from dataclasses import replace
from datetime import timedelta

import pytest
from world import World

from app.application.audit import SYSTEM, AuditDraft, write_audit
from app.application.context import accepted_request_id, request_scope
from app.application.results import Forbidden, Refused
from app.application.runtime import WORKER_NAME
from app.application.system import (
    RequestTrace,
    check_audit_chain,
    lookup_request,
    reset_demo,
    set_source_fault,
    set_worker_paused,
    system_state,
)
from app.application.worker import BackgroundWorker
from app.domain.audit import AuditAction, ChainBroken, ChainIntact
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import UserRole
from app.domain.facts import SourceKind
from app.domain.system import FaultMode, Faults, Health, OpsConfig

OFFICER = "officer@example.ru"
SUPPORT = "support@example.ru"


def health_of(world: World, name: str) -> Health:
    state = system_state(world.rt)
    return next(c.health for c in state.components if c.name == name)


def start_worker(world: World) -> BackgroundWorker:
    worker = BackgroundWorker(world.worker)
    with world.storage.transaction() as repos:
        repos.heartbeats.start(WORKER_NAME, world.clock.now())
    return worker


def submitted(world: World) -> Application:
    client = world.register()
    return world.submit(client, world.onboard(client))


# --- номер запроса ---


def test_valid_request_id_is_kept_and_invalid_is_replaced() -> None:
    assert accepted_request_id("abc-123") == "abc-123"
    replaced = accepted_request_id("плохой номер")
    assert replaced != "плохой номер"
    assert len(accepted_request_id("x" * 65)) == len(replaced)
    assert accepted_request_id(None) != accepted_request_id(None)


def test_audit_event_carries_the_request_id_of_its_request() -> None:
    world = World()
    client = world.register()
    with request_scope("req-42"):
        application = world.submit(client, world.onboard(client))
    submitted_event = next(
        e for e in world.tables.audit if e.action is AuditAction.APPLICATION_SUBMITTED
    )
    assert submitted_event.request_id == "req-42"
    assert application.id == submitted_event.application_id


def test_transition_is_recorded_with_from_and_to_status() -> None:
    world = World()
    submitted(world)
    world.decide_in_background()
    decision = next(e for e in world.tables.audit if e.action is AuditAction.AUTO_DECISION)
    assert (decision.from_status, decision.to_status) == ("in_processing", "approved")


# --- сердцебиение ---


def test_worker_tick_is_recorded_and_stale_heartbeat_is_down() -> None:
    world = World()
    worker = start_worker(world)
    worker.run_once()
    assert health_of(world, "worker") is Health.OK
    beat = world.tables.heartbeats[WORKER_NAME]
    assert beat.ticks == 1
    world.clock.advance(timedelta(seconds=30))
    assert health_of(world, "worker") is Health.DOWN


def test_missing_heartbeat_is_down() -> None:
    assert health_of(World(), "worker") is Health.DOWN


def test_worker_failure_is_kept_in_the_heartbeat_without_stopping_the_tick() -> None:
    world = World()
    worker = start_worker(world)

    def broken(_runtime: object) -> int:
        raise RuntimeError("секретные данные клиента")

    assert worker._safely(broken) == 0  # noqa: SLF001
    worker._beat()  # noqa: SLF001
    error = world.tables.heartbeats[WORKER_NAME].last_error
    assert error is not None
    assert "RuntimeError" in error
    assert "секретные" not in error


def test_paused_worker_does_not_run_steps() -> None:
    world = World()
    start_worker(world).run_once()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    submitted(world)
    assert set_worker_paused(world.rt, officer, paused=True) is None
    world.clock.advance(timedelta(seconds=10))
    worker = BackgroundWorker(world.worker)
    assert worker.run_once() == 0
    assert health_of(world, "worker") is Health.DEGRADED
    assert set_worker_paused(world.rt, officer, paused=False) is None
    assert worker.run_once() > 0


# --- сторож ---


def stuck_world(*, minutes: int) -> tuple[World, Application]:
    world = World(ops=OpsConfig(demo_tools=True, stuck_processing=timedelta(minutes=5)))
    start_worker(world)
    application = submitted(world)
    world.clock.advance(timedelta(minutes=minutes))
    return world, application


def paused_decisions(world: World) -> None:
    """Штатное решение не успевает: оставляем заявку «В обработке» (источник решений недоступен)."""
    world.tables.applications = [
        replace(a, status=ApplicationStatus.IN_PROCESSING) for a in world.tables.applications
    ]


def test_watchdog_hands_a_long_stuck_application_to_a_specialist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(ops=OpsConfig(demo_tools=True, stuck_processing=timedelta(minutes=5)))
    start_worker(world)
    application = submitted(world)
    world.clock.advance(timedelta(minutes=6))
    # Штатный шаг сломан: решение не проходит, заявка остаётся «В обработке».
    from app.application import lifecycle  # noqa: PLC0415

    def broken(*_args: object) -> bool:
        raise TypeError("сбой")

    monkeypatch.setattr(lifecycle, "_decide", broken)
    lifecycle.watchdog(world.worker)
    handed = world.application(application.id)
    assert handed.status is ApplicationStatus.MANUAL_REVIEW
    event = next(e for e in world.tables.audit if e.action is AuditAction.STUCK_HANDED_OVER)
    assert event.actor_id is None
    assert "не обработана автоматически" in (event.reason or "")


def test_watchdog_waits_after_a_fresh_start_of_the_worker() -> None:
    world = World(ops=OpsConfig(demo_tools=True, stuck_processing=timedelta(minutes=5)))
    application = submitted(world)
    world.clock.advance(timedelta(minutes=10))
    start_worker(world)
    from app.application.lifecycle import watchdog  # noqa: PLC0415

    assert watchdog(world.worker) == 0
    assert world.application(application.id).status is not ApplicationStatus.MANUAL_REVIEW


def test_watchdog_does_not_touch_decided_or_paused() -> None:
    world, application = stuck_world(minutes=6)
    from app.application.lifecycle import watchdog  # noqa: PLC0415

    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    set_worker_paused(world.rt, officer, paused=True)
    assert watchdog(world.worker) == 0
    set_worker_paused(world.rt, officer, paused=False)
    world.decide_in_background()
    assert world.application(application.id).status is ApplicationStatus.APPROVED


def test_signed_but_not_disbursed_is_reported_not_changed() -> None:
    world = World(ops=OpsConfig(demo_tools=True, stuck_signed=timedelta(minutes=2)))
    start_worker(world)
    application = submitted(world)
    world.tables.applications = [
        replace(a, status=ApplicationStatus.SIGNED, updated_at=world.clock.now())
        for a in world.tables.applications
    ]
    world.clock.advance(timedelta(minutes=3))
    state = system_state(world.rt)
    watchdog = next(c for c in state.components if c.name == "watchdog")
    assert watchdog.health is Health.DEGRADED
    assert world.application(application.id).status is ApplicationStatus.SIGNED


# --- источники ---


def test_source_goes_down_degrades_and_recovers() -> None:
    world = World()
    now = world.clock.now()
    world.monitor.record(SourceKind.REGISTRY, now, ok=True)
    assert health_of(world, "registry") is Health.OK
    world.monitor.record(SourceKind.REGISTRY, now + timedelta(seconds=1), ok=False)
    world.clock.advance(timedelta(seconds=2))
    assert health_of(world, "registry") is Health.DEGRADED
    world.monitor.record(SourceKind.REGISTRY, world.clock.now(), ok=True)
    world.clock.advance(timedelta(seconds=2))
    assert health_of(world, "registry") is Health.DEGRADED
    world.clock.advance(timedelta(seconds=70))
    world.monitor.record(SourceKind.REGISTRY, world.clock.now(), ok=True)
    assert health_of(world, "registry") is Health.OK


def test_source_with_only_failures_is_down_and_other_source_is_unaffected() -> None:
    world = World()
    world.monitor.record(SourceKind.BUREAU, world.clock.now(), ok=False)
    assert health_of(world, "bureau") is Health.DOWN
    assert health_of(world, "registry") is Health.OK


def test_failed_source_calls_are_noted_by_the_worker() -> None:
    world = World()
    client = world.register()
    world.registry.unavailable = True
    world.company_for(client)
    world.run_worker()
    assert health_of(world, "registry") is Health.DOWN


def test_status_reasons_never_contain_exception_text() -> None:
    world = World()
    world.monitor.record(SourceKind.REGISTRY, world.clock.now(), ok=False)
    for component in system_state(world.rt).components:
        assert "Traceback" not in component.detail
        assert "Error" not in component.detail


# --- цепочка аудита ---


def test_untouched_audit_chain_is_intact() -> None:
    world = World()
    submitted(world)
    world.decide_in_background()
    result = check_audit_chain(world.rt)
    assert isinstance(result, ChainIntact)
    assert result.checked == len(world.tables.audit) > 0


def test_empty_audit_chain_is_intact() -> None:
    assert check_audit_chain(World().rt) == ChainIntact(checked=0)


def test_tampered_record_breaks_the_chain_at_that_record() -> None:
    world = World()
    submitted(world)
    world.decide_in_background()
    chain = world.tables.chain
    target = chain[1]
    forged = replace(target.event, summary="Подменённое описание")
    world.tables.chain[1] = replace(target, event=forged)
    result = check_audit_chain(world.rt)
    assert isinstance(result, ChainBroken)
    assert result.seq == target.seq
    assert result.event_id == target.event.id


def test_removed_record_breaks_the_chain_after_the_gap() -> None:
    world = World()
    submitted(world)
    world.decide_in_background()
    removed = world.tables.chain.pop(0)
    result = check_audit_chain(world.rt)
    assert isinstance(result, ChainBroken)
    assert result.seq == removed.seq + 1


# --- сбои и сброс режима показа ---


def test_only_credit_officer_may_use_demo_tools_when_enabled() -> None:
    world = World()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    support = world.staff(UserRole.SUPPORT, SUPPORT)
    client = world.register()
    for user in (support, client):
        assert isinstance(
            set_source_fault(world.rt, user, SourceKind.REGISTRY, FaultMode.DOWN), Forbidden
        )
        assert isinstance(reset_demo(world.rt, user), Forbidden)
    changed = set_source_fault(world.rt, officer, SourceKind.REGISTRY, FaultMode.DOWN)
    assert changed == Faults(registry=FaultMode.DOWN)
    assert health_of(world, "registry") is Health.DOWN
    assert any(e.action is AuditAction.DEMO_FAULT_CHANGED for e in world.tables.audit)


def test_demo_tools_are_forbidden_when_the_mode_is_off() -> None:
    world = World(ops=OpsConfig(demo_tools=False))
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    assert isinstance(
        set_source_fault(world.rt, officer, SourceKind.BUREAU, FaultMode.SLOW), Forbidden
    )
    assert isinstance(reset_demo(world.rt, officer), Forbidden)
    assert isinstance(set_worker_paused(world.rt, officer, paused=True), Forbidden)


def test_pausing_before_the_worker_started_is_refused() -> None:
    world = World()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    assert isinstance(set_worker_paused(world.rt, officer, paused=True), Refused)


def test_demo_reset_wipes_data_and_leaves_an_anchor_in_the_new_journal() -> None:
    world = World()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    submitted(world)
    before = len(world.tables.audit)
    last = world.tables.chain[-1].hash
    assert reset_demo(world.rt, officer) is None
    assert world.tables.applications == []
    first = world.tables.audit[0]
    assert first.action is AuditAction.DEMO_RESET
    assert str(before) in (first.reason or "")
    assert last in (first.reason or "")
    assert isinstance(check_audit_chain(world.rt), ChainIntact)
    assert any(user.email.value == "anna@example.ru" for user in world.tables.users)


# --- поиск по номеру запроса ---


def lookup_world() -> tuple[World, str]:
    world = World()
    client = world.register()
    with request_scope("req-lookup"):
        world.submit(client, world.onboard(client))
        from app.application.support import NewTicket, open_ticket  # noqa: PLC0415
        from app.domain.support import TicketTopic  # noqa: PLC0415

        open_ticket(
            world.rt, client, NewTicket(topic=TicketTopic.QUESTION, subject="Вопрос", text="Текст")
        )
    return world, "req-lookup"


def test_support_sees_only_ticket_events_and_is_told_about_hidden_ones() -> None:
    world, request_id = lookup_world()
    support = world.staff(UserRole.SUPPORT, SUPPORT)
    result = lookup_request(world.rt, support, request_id)
    assert isinstance(result, RequestTrace)
    assert result.events
    assert all(e.ticket_id is not None for e in result.events)
    assert result.hidden > 0


def test_officer_sees_application_events_but_not_ticket_events() -> None:
    world, request_id = lookup_world()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    result = lookup_request(world.rt, officer, request_id)
    assert isinstance(result, RequestTrace)
    assert any(e.action is AuditAction.APPLICATION_SUBMITTED for e in result.events)
    assert all(e.ticket_id is None for e in result.events)


def test_client_cannot_look_up_requests() -> None:
    world = World()
    client = world.register()
    assert isinstance(lookup_request(world.rt, client, "x"), Forbidden)


def test_unknown_request_id_finds_nothing() -> None:
    world = World()
    support = world.staff(UserRole.SUPPORT, SUPPORT)
    result = lookup_request(world.rt, support, "nothing-here")
    assert isinstance(result, RequestTrace)
    assert result.events == ()


@pytest.mark.parametrize("action", [AuditAction.APPLICATION_VIEWED, AuditAction.STUCK_HANDED_OVER])
def test_new_actions_can_be_written_to_the_audit(action: AuditAction) -> None:
    world = World()
    with world.storage.transaction() as repos:
        write_audit(
            repos,
            world.ids,
            world.clock.now(),
            SYSTEM,
            AuditDraft(action=action, summary="Проверка"),
        )
    assert world.tables.audit[-1].action is action


def test_tick_request_ids_differ_between_launches_of_the_worker() -> None:
    world = World()
    first = BackgroundWorker(world.worker)
    second = BackgroundWorker(world.worker)
    assert first._launch != second._launch  # noqa: SLF001
    assert first._launch  # noqa: SLF001
