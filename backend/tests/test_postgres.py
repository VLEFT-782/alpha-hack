"""Проверка хранилища на настоящей PostgreSQL: те же сценарии, что на заглушке."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from world import LLC_INN, PASSWORD, World

from app.application.accounts import (
    EmailTaken,
    Password,
    Registered,
    RegistrationData,
    register_user,
)
from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRequest,
    submit_application,
)
from app.application.company_steps import CompanyOpened, CompanyTaken, start_company
from app.application.demo import STAFF
from app.application.dossier import Dossier, load_dossier
from app.application.lifecycle import Acknowledgement, sign_contract
from app.application.progress import client_progress, count_updates, mark_seen, record_view
from app.application.results import Refused
from app.application.runtime import WORKER_NAME
from app.application.system import check_audit_chain, reset_demo
from app.domain.audit import AuditAction, ChainBroken, ChainIntact, Decider
from app.domain.credit import NeedRequest
from app.domain.dossier import Company, UserRole
from app.domain.facts import FactCode, SourceKind
from app.domain.identity import parse_email, parse_person_name, parse_phone
from app.domain.money import Money, TermMonths
from app.logic.decision import RULES_VERSION
from app.ports.repositories import DuplicateError
from app.storage.migrate import alembic_config
from app.storage.postgres import PostgresStorage

NEED = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))


def pg_world(engine: Engine) -> World:
    return World(storage=PostgresStorage(engine))


def test_migrations_create_all_tables(postgres_engine: Engine) -> None:
    with postgres_engine.connect() as connection:
        names = {
            row[0]
            for row in connection.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
        }
    expected = {"users", "sessions", "companies", "memberships", "facts", "consents"}
    assert expected <= names
    assert {"source_requests", "source_responses", "applications"} <= names


def test_duplicate_email_is_detected_by_the_database(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    storage = PostgresStorage(postgres_engine)
    with pytest.raises(DuplicateError), storage.transaction() as repos:
        repos.users.add(user)


def _add_company_then_fail(world: World, company: Company, message: str) -> None:
    with world.storage.transaction() as repos:
        repos.companies.add(company)
        raise RuntimeError(message)


def test_failed_transaction_is_rolled_back(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    company = Company(id=world.ids.new_id(), inn=LLC_INN, created_at=world.clock.now())
    message = "сбой"
    with pytest.raises(RuntimeError, match=message):
        _add_company_then_fail(world, company, message)
    with world.storage.transaction() as repos:
        assert repos.companies.find_by_inn(LLC_INN) is None


def test_registration_and_duplicate_email(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    assert user.email.value == "anna@example.ru"
    again = register_user(world.rt, _registration())
    assert isinstance(again, EmailTaken)


def _registration() -> RegistrationData:
    return RegistrationData(
        email=parse_email("anna@example.ru"),
        password=Password(value=PASSWORD),
        name=parse_person_name("Иванова", "Анна", "Сергеевна"),
        phone=parse_phone("+79000000000"),
    )


def test_second_user_cannot_take_a_registered_company(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    first = world.register()
    second = world.register("boris@example.ru")
    assert isinstance(start_company(world.rt, first, LLC_INN), CompanyOpened)
    assert isinstance(start_company(world.rt, second, LLC_INN), CompanyTaken)


def test_full_client_path_on_postgres(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    company_id = world.onboard(user)
    dossier = load_dossier(world.rt, user, company_id)
    assert isinstance(dossier, Dossier)
    assert dossier.readiness.can_submit
    assert dossier.snapshot.find_int(FactCode.BUREAU_SCORE) == 780
    submission = SubmissionRequest(
        company_id=company_id, product_code="working-capital", need=NEED, request_key="k-1"
    )
    first = submit_application(world.rt, user, submission)
    second = submit_application(world.rt, user, submission)
    assert isinstance(first, ApplicationCreated)
    assert isinstance(second, ApplicationExists)
    assert second.application.id == first.application.id
    assert first.application.snapshot


def test_retry_after_outage_on_postgres(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    company_id = world.company_for(user)
    world.registry.unavailable = True
    world.run_worker()
    world.registry.unavailable = False
    world.clock.advance(timedelta(minutes=2))
    assert world.run_worker() == 1
    dossier = load_dossier(world.rt, user, company_id)
    assert isinstance(dossier, Dossier)
    assert dossier.snapshot.find(FactCode.LEGAL_NAME) is not None


def test_claimed_request_is_not_given_twice(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    world.company_for(user)
    now = world.clock.now()
    with world.storage.transaction() as repos:
        first = repos.requests.claim_due(now, now + timedelta(seconds=30), 10)
    with world.storage.transaction() as repos:
        second = repos.requests.claim_due(now, now + timedelta(seconds=30), 10)
    assert len(first) == 1
    assert second == ()


def test_registration_result_type(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    result = register_user(world.rt, _registration())
    assert isinstance(result, Registered)


def test_migration_resolves_duplicates_from_older_schema(postgres_engine: Engine) -> None:
    # База, созданная до ограничений «одна открытая заявка» и «одно обращение на клиента».
    world = pg_world(postgres_engine)
    user = world.register()
    company_id = world.onboard(user)
    original = world.submit(user, company_id)
    config = alembic_config()
    with postgres_engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0002")
        columns = [
            row[0]
            for row in connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'applications' AND column_name NOT IN "
                    "('id', 'request_key', 'created_at')"
                )
            )
        ]
        listed = ", ".join(columns)
        connection.execute(
            text(
                f"INSERT INTO applications (id, request_key, created_at, {listed}) "  # noqa: S608
                f"SELECT gen_random_uuid(), 'k-2', created_at + interval '1 minute', {listed} "
                "FROM applications"
            )
        )
        for ticket, message in (("t1", "m1"), ("t2", "m2")):
            connection.execute(
                text(
                    "INSERT INTO support_tickets (id, user_id, topic, subject, status, version, "
                    "created_at, updated_at) VALUES (gen_random_uuid(), :user, 'question', :s, "
                    "'open', 1, now(), now())"
                ),
                {"user": user.id, "s": ticket},
            )
            connection.execute(
                text(
                    "INSERT INTO support_messages (id, ticket_id, author_id, author_kind, text, "
                    "created_at) SELECT gen_random_uuid(), id, :user, 'client', :m, now() "
                    "FROM support_tickets WHERE subject = :s"
                ),
                {"user": user.id, "m": message, "s": ticket},
            )
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    with postgres_engine.connect() as connection:
        tickets = connection.execute(text("SELECT subject FROM support_tickets")).scalars().all()
        in_kept = connection.execute(text("SELECT count(*) FROM support_messages")).scalar_one()
        open_count = connection.execute(
            text("SELECT count(*) FROM applications WHERE status NOT IN ('withdrawn', 'rejected')")
        ).scalar_one()
        older = connection.execute(
            text("SELECT status FROM applications WHERE id = :id"), {"id": original.id}
        ).scalar_one()
    assert len(tickets) == 1
    assert in_kept == 2
    assert open_count == 1
    assert older == "withdrawn"


def test_database_allows_a_new_application_after_approval_only(postgres_engine: Engine) -> None:
    world = World(storage=PostgresStorage(postgres_engine), extended_process=False)
    user = world.register()
    company_id = world.onboard(user)
    first = world.submit(user, company_id)
    with pytest.raises(AssertionError):
        world.submit(user, company_id)
    with postgres_engine.begin() as connection:
        connection.execute(
            text("UPDATE applications SET status = 'approved' WHERE id = :id"), {"id": first.id}
        )
    second = world.submit(user, company_id)
    assert second.id != first.id


def test_signing_into_a_busy_company_is_refused_not_a_server_error(postgres_engine: Engine) -> None:
    # Режим переключили на той же базе: одобренная заявка не занимала компанию, подали вторую.
    manual = World(storage=PostgresStorage(postgres_engine), extended_process=False)
    user = manual.register()
    company_id = manual.onboard(user)
    first = manual.submit(user, company_id)
    with postgres_engine.begin() as connection:
        connection.execute(
            text("UPDATE applications SET status = 'approved' WHERE id = :id"), {"id": first.id}
        )
    manual.submit(user, company_id)
    extended_rt = replace(manual.rt, extended_process=True)
    refused = sign_contract(extended_rt, user, first.id, Acknowledgement(read_terms=True))
    assert isinstance(refused, Refused)


def test_audit_chain_is_intact_on_postgres_and_detects_tampering(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    world.submit(user, world.onboard(user))
    world.decide_in_background()
    result = check_audit_chain(world.rt)
    assert isinstance(result, ChainIntact)
    assert result.checked >= 2
    # Подмена записи в обход приложения: триггер отключают, цепочка это замечает.
    with postgres_engine.begin() as connection:
        trigger = "audit_events_append_only"
        connection.execute(text(f"ALTER TABLE audit_events DISABLE TRIGGER {trigger}"))
        first = "(SELECT min(seq) FROM audit_events)"
        tamper = f"UPDATE audit_events SET summary = 'Подмена' WHERE seq = {first}"  # noqa: S608
        connection.execute(text(tamper))
        connection.execute(text(f"ALTER TABLE audit_events ENABLE TRIGGER {trigger}"))
    broken = check_audit_chain(world.rt)
    assert isinstance(broken, ChainBroken)
    assert broken.seq == 1


def test_audit_rows_cannot_be_updated_or_truncated_without_the_demo_flag(
    postgres_engine: Engine,
) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    world.submit(user, world.onboard(user))
    for statement in ("UPDATE audit_events SET summary = 'x'", "TRUNCATE audit_events CASCADE"):
        with pytest.raises(DBAPIError), postgres_engine.begin() as connection:
            connection.execute(text(statement))


def test_demo_reset_on_postgres_wipes_everything_and_anchors_the_journal(
    postgres_engine: Engine,
) -> None:
    world = pg_world(postgres_engine)
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    user = world.register()
    world.submit(user, world.onboard(user))
    with postgres_engine.connect() as connection:
        removed = connection.execute(text("SELECT count(*) FROM audit_events")).scalar_one()
    assert reset_demo(world.rt, officer) is None
    with postgres_engine.connect() as connection:
        events = connection.execute(text("SELECT action, reason, seq FROM audit_events")).all()
        applications = connection.execute(text("SELECT count(*) FROM applications")).scalar_one()
        users = connection.execute(text("SELECT count(*) FROM users")).scalar_one()
    assert applications == 0
    assert users == len(STAFF) + 1
    assert [e[0] for e in events] == ["demo_reset"]
    assert str(removed) in events[0][1]
    assert isinstance(check_audit_chain(world.rt), ChainIntact)


def test_migration_numbers_and_hashes_old_audit_records(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    world.submit(user, world.onboard(user))
    config = alembic_config()
    with postgres_engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0003")
        probe = text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'audit_events'"
        )
        columns = connection.execute(probe).scalars().all()
        assert "hash" not in columns
        command.upgrade(config, "head")
    result = check_audit_chain(world.rt)
    assert isinstance(result, ChainIntact)
    assert result.checked > 0


def test_heartbeat_monitor_and_seen_on_postgres(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    application = world.submit(user, world.onboard(user))
    now = world.clock.now()
    with world.storage.transaction() as repos:
        repos.heartbeats.start(WORKER_NAME, now)
        repos.heartbeats.beat(WORKER_NAME, now + timedelta(seconds=1), "ошибка")
        repos.heartbeats.set_paused(WORKER_NAME, paused=True)
        repos.seen.mark(user.id, application.id, "in_processing", now)
        repos.seen.mark(user.id, application.id, "approved", now)
    with world.storage.transaction() as repos:
        beat = repos.heartbeats.find(WORKER_NAME)
        seen = repos.seen.statuses_for(user.id)
        by_status = dict(repos.monitor.applications_by_status())
        queues = repos.monitor.source_queues()
    assert beat is not None
    assert (beat.ticks, beat.paused, beat.last_error) == (1, True, "ошибка")
    assert seen == ((application.id, "approved"),)
    assert by_status["in_processing"] == 1
    assert {q.source for q in queues} == {SourceKind.REGISTRY, SourceKind.BUREAU}


def test_guided_progress_on_postgres(postgres_engine: Engine) -> None:
    world = pg_world(postgres_engine)
    user = world.register()
    application = world.submit(user, world.onboard(user))
    mark_seen(world.rt, user, application)
    assert count_updates(world.rt, user) == 0
    world.decide_in_background()
    assert count_updates(world.rt, user) == 1
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    record_view(world.rt, officer, application.id)
    record_view(world.rt, officer, application.id)
    progress = client_progress(world.rt, world.application(application.id))
    texts = [entry.text for entry in progress.history]
    assert texts.count("Сотрудник банка открыл заявку") == 1
    assert progress.live.decided_by is Decider.SYSTEM
    with world.storage.transaction() as repos:
        events = repos.audit.list_for_application(application.id)
    auto = next(e for e in events if e.action is AuditAction.AUTO_DECISION)
    assert auto.rules_version == RULES_VERSION
