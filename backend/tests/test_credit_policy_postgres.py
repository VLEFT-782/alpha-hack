"""REQ-FUN-022, REQ-QLT-012: политика и атомарность переходов в PostgreSQL."""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from threading import Barrier, Lock
from uuid import UUID

from alembic import command
from sqlalchemy import Engine, update
from test_credit_policy import accepted_counter
from world import World

from app.application.policy import (
    PolicyDraft,
    activate_policy,
    active_policy,
    create_policy_draft,
)
from app.application.results import Forbidden, Refused
from app.application.review import Replay, replay_decision
from app.domain.audit import AuditAction, AuditScope
from app.domain.credit import ApplicationStatus
from app.domain.dossier import User, UserRole
from app.domain.money import Money
from app.domain.policy import BUILTIN_POLICY, PolicyStatus, PolicyVersion
from app.storage import tables
from app.storage.migrate import alembic_config
from app.storage.postgres import PostgresStorage


class FakeConcurrentIds:
    """Детерминированные уникальные номера для двух потоков, отдельно от World.ids."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counter = 1_000_000

    def new_id(self) -> UUID:
        with self._lock:
            self._counter += 1
            return UUID(int=self._counter)

    def new_token(self) -> str:
        return self.new_id().hex


def create_draft(world: World, author: User) -> PolicyVersion:
    result = create_policy_draft(
        world.rt,
        author,
        PolicyDraft(params=replace(BUILTIN_POLICY, auto_approve_from=100), note="Строгая оценка"),
    )
    assert isinstance(result, PolicyVersion)
    return result


def test_req_fun_022_policy_activation_persists_version_and_audit(postgres_engine: Engine) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    author = world.staff(UserRole.CREDIT_OFFICER, "pg-author@example.ru")
    reviewer = world.staff(UserRole.CREDIT_OFFICER, "pg-reviewer@example.ru")
    created = create_draft(world, author)

    result = activate_policy(world.rt, reviewer, created.id)

    assert isinstance(result, PolicyVersion)
    with PostgresStorage(postgres_engine).transaction() as repos:
        persisted = repos.policies.find_by_id(created.id)
        assert persisted == result
        assert persisted.status is PolicyStatus.ACTIVE
        assert persisted.activated_by == reviewer.id
        assert active_policy(repos).label == created.label
        events = repos.audit.list_recent(AuditScope.APPLICATIONS, 100)
    assert [event.action for event in events] == [
        AuditAction.POLICY_ACTIVATED,
        AuditAction.POLICY_DRAFTED,
    ]
    assert all(created.label in event.summary for event in events)
    assert all(event.rules_version == created.label for event in events)


def test_req_fun_022_stale_status_update_preserves_policy_row(postgres_engine: Engine) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    author = world.staff(UserRole.CREDIT_OFFICER, "pg-cas-author@example.ru")
    created = create_draft(world, author)

    with world.storage.transaction() as repos:
        changed = repos.policies.set_status(
            created.id,
            PolicyStatus.DISCARDED,
            expected_status=PolicyStatus.ACTIVE,
        )

    assert not changed
    with world.storage.transaction() as repos:
        assert repos.policies.find_by_id(created.id) == created


def test_req_fun_022_share_precision_matches_audit_after_roundtrip(postgres_engine: Engine) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    author = world.staff(UserRole.CREDIT_OFFICER, "pg-precision-author@example.ru")
    share = Decimal("0.30001")

    created = create_policy_draft(
        world.rt,
        author,
        PolicyDraft(params=replace(BUILTIN_POLICY, auto_payment_share=share), note="Точная доля"),
    )

    assert isinstance(created, PolicyVersion)
    with world.storage.transaction() as repos:
        saved = repos.policies.find_by_id(created.id)
        events = repos.audit.list_recent(AuditScope.APPLICATIONS, 100)
    assert saved is not None
    assert saved.params.auto_payment_share == share
    recorded_share = re.search(r"платёж до ([\d.]+)%", events[0].summary)
    assert recorded_share is not None
    assert Decimal(recorded_share.group(1)) / 100 == saved.params.auto_payment_share


def test_req_fun_022_concurrent_activation_has_one_winner_and_one_audit(
    postgres_engine: Engine,
) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    author = world.staff(UserRole.CREDIT_OFFICER, "pg-race-author@example.ru")
    reviewers = (
        world.staff(UserRole.CREDIT_OFFICER, "pg-race-first@example.ru"),
        world.staff(UserRole.CREDIT_OFFICER, "pg-race-second@example.ru"),
    )
    created = create_draft(world, author)
    runtime = replace(world.rt, ids=FakeConcurrentIds())
    start = Barrier(2)

    def activate(reviewer: User) -> PolicyVersion | Refused | Forbidden:
        start.wait(timeout=10)
        return activate_policy(runtime, reviewer, created.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(activate, reviewer) for reviewer in reviewers]
        results = [future.result(timeout=20) for future in futures]

    assert sum(isinstance(result, PolicyVersion) for result in results) == 1
    assert sum(isinstance(result, Refused) for result in results) == 1
    with world.storage.transaction() as repos:
        active = repos.policies.active()
        assert active is not None
        assert active.id == created.id
        events = repos.audit.list_recent(AuditScope.APPLICATIONS, 100)
    assert sum(event.action is AuditAction.POLICY_ACTIVATED for event in events) == 1


def test_req_qlt_012_original_terms_survive_counter_acceptance_roundtrip(
    postgres_engine: Engine,
) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    officer = world.staff(UserRole.CREDIT_OFFICER, "pg-counter@example.ru")

    application = accepted_counter(world, officer)
    loaded = world.application(application.id)
    result = replay_decision(world.rt, officer, loaded.id)

    assert loaded.amount == Money(amount=Decimal(1_000_000))
    assert loaded.decision_terms is not None
    assert loaded.decision_terms.amount == Money(amount=Decimal(4_000_000))
    assert isinstance(result, Replay)
    assert result.matches
    assert result.recomputed_status == ApplicationStatus.MANUAL_REVIEW.value


def test_req_qlt_012_legacy_counter_without_original_terms_is_not_replayed(
    postgres_engine: Engine,
) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    officer = world.staff(UserRole.CREDIT_OFFICER, "pg-legacy-counter@example.ru")
    application = accepted_counter(world, officer)
    # Синтетическая запись старой схемы: обходим write-once при подготовке данных.
    with postgres_engine.begin() as connection:
        connection.execute(
            update(tables.applications)
            .where(tables.applications.c.id == application.id)
            .values(decision_terms=None)
        )

    result = replay_decision(world.rt, officer, application.id)

    assert isinstance(result, Refused)
    assert "Исходные условия" in result.reason
    assert "не сохранены" in result.reason


def test_req_qlt_012_original_decision_terms_cannot_be_overwritten(postgres_engine: Engine) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    officer = world.staff(UserRole.CREDIT_OFFICER, "pg-snapshot-write@example.ru")
    application = accepted_counter(world, officer)
    altered = replace(
        application, decision_terms=application.terms, version=application.version + 1
    )

    with world.storage.transaction() as repos:
        assert repos.applications.save(altered, expected_version=application.version)

    loaded = world.application(application.id)
    assert loaded.decision_terms == application.decision_terms
    assert loaded.decision_terms != altered.decision_terms


def test_req_qlt_012_migration_backfills_only_unambiguous_original_terms(
    postgres_engine: Engine,
) -> None:
    world = World(storage=PostgresStorage(postgres_engine))
    officer = world.staff(UserRole.CREDIT_OFFICER, "pg-backfill@example.ru")
    accepted = accepted_counter(world, officer)
    ordinary = replace(
        accepted,
        id=world.ids.new_id(),
        request_key=world.ids.new_token(),
        decision_terms=None,
    )
    with world.storage.transaction() as repos:
        repos.applications.add(ordinary)

    with postgres_engine.begin() as connection:
        config = alembic_config()
        config.attributes["connection"] = connection
        command.downgrade(config, "0005")
        command.upgrade(config, "0006")

    assert world.application(ordinary.id).decision_terms == ordinary.terms
    assert world.application(accepted.id).decision_terms is None
    result = replay_decision(world.rt, officer, accepted.id)
    assert isinstance(result, Refused)
