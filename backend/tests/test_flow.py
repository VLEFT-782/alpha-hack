from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from world import ENTREPRENEUR_INN, LLC_INN, PASSWORD, World, llc_record

from app.application.accounts import (
    MAX_FAILED_LOGINS,
    SESSION_TTL,
    EmailTaken,
    LoggedIn,
    LoginFailed,
    LoginLocked,
    Password,
    Registered,
    RegistrationData,
    find_auth,
    login,
    logout,
    register_user,
)
from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
)
from app.application.company_steps import (
    CompanyOpened,
    CompanyTaken,
    confirm_company,
    give_bureau_consent,
    revoke_bureau_consent,
    start_company,
)
from app.application.dossier import Dossier, load_dossier, refresh_stale_sources
from app.application.offers import OffersUnavailable, OffersView, calculate_offers
from app.application.results import NoAccess, NotReady, Saved
from app.domain.base import InvariantError
from app.domain.credit import NeedRequest, Suitable
from app.domain.dossier import RequestStatus, User
from app.domain.facts import HISTORY_NONE, FactCode, SourceKind
from app.domain.identity import parse_email, parse_person_name, parse_phone
from app.domain.money import Money, TermMonths
from app.logic.readiness import BlockerKind, ConsentState, SourceState
from app.ports.services import BureauNoHistory, RegistryNotFound

NEED = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))


def loaded(world: World, user: User, company_id: UUID) -> Dossier:
    dossier = load_dossier(world.rt, user, company_id)
    assert isinstance(dossier, Dossier)
    return dossier


def blocker_kinds(dossier: Dossier) -> set[BlockerKind]:
    return {blocker.kind for blocker in dossier.readiness.blockers}


def registration(email: str = "boris@example.ru") -> RegistrationData:
    return RegistrationData(
        email=parse_email(email),
        password=Password(value=PASSWORD),
        name=parse_person_name("Петров", "Борис", ""),
        phone=parse_phone("+79001112233"),
    )


# --- вход и учётные записи -------------------------------------------------


def test_registration_stores_hash_and_personal_data_consent() -> None:
    # ADR-0014: пароль хранится только хэшем; согласие на обработку данных фиксируется.
    world = World()
    result = register_user(world.rt, registration())
    assert isinstance(result, Registered)
    assert result.user.password_hash != PASSWORD
    assert len(world.tables.consents) == 1


def test_duplicate_email_is_refused() -> None:
    world = World()
    register_user(world.rt, registration())
    assert isinstance(register_user(world.rt, registration()), EmailTaken)
    assert len(world.tables.users) == 1


def test_short_password_cannot_be_created() -> None:
    with pytest.raises(InvariantError):
        Password(value="short")


def test_login_opens_a_session_that_can_be_found() -> None:
    world = World()
    world.register()
    result = login(world.rt, parse_email("anna@example.ru"), PASSWORD)
    assert isinstance(result, LoggedIn)
    auth = find_auth(world.rt, result.token)
    assert auth is not None
    assert auth.user.email.value == "anna@example.ru"
    assert result.token not in {s.token_hash for s in world.tables.sessions}


def test_wrong_password_and_unknown_user_are_indistinguishable() -> None:
    world = World()
    world.register()
    wrong = login(world.rt, parse_email("anna@example.ru"), "wrong-password-1")
    unknown = login(world.rt, parse_email("nobody@example.ru"), "wrong-password-1")
    assert isinstance(wrong, LoginFailed)
    assert isinstance(unknown, LoginFailed)


def test_login_locks_after_repeated_failures_even_with_right_password() -> None:
    # ADR-0014: защита от перебора.
    world = World()
    world.register()
    for _ in range(MAX_FAILED_LOGINS):
        login(world.rt, parse_email("anna@example.ru"), "wrong-password-1")
    assert isinstance(login(world.rt, parse_email("anna@example.ru"), PASSWORD), LoginLocked)


def test_lock_expires_with_time() -> None:
    world = World()
    world.register()
    for _ in range(MAX_FAILED_LOGINS):
        login(world.rt, parse_email("anna@example.ru"), "wrong-password-1")
    world.clock.advance(timedelta(minutes=16))
    assert isinstance(login(world.rt, parse_email("anna@example.ru"), PASSWORD), LoggedIn)


def test_expired_session_is_rejected_and_removed() -> None:
    world = World()
    world.register()
    result = login(world.rt, parse_email("anna@example.ru"), PASSWORD)
    assert isinstance(result, LoggedIn)
    world.clock.advance(SESSION_TTL + timedelta(seconds=1))
    assert find_auth(world.rt, result.token) is None
    assert world.tables.sessions == []


def test_logout_closes_the_session() -> None:
    world = World()
    world.register()
    result = login(world.rt, parse_email("anna@example.ru"), PASSWORD)
    assert isinstance(result, LoggedIn)
    logout(world.rt, result.token)
    assert find_auth(world.rt, result.token) is None


# --- компания и источники --------------------------------------------------


def test_starting_a_company_queues_a_registry_request() -> None:
    # REQ-FUN-012
    world = World()
    user = world.register()
    opened = start_company(world.rt, user, LLC_INN)
    assert isinstance(opened, CompanyOpened)
    request = world.tables.requests[0]
    assert request.source is SourceKind.REGISTRY
    assert request.status is RequestStatus.PENDING


def test_second_user_cannot_open_an_existing_company() -> None:
    # REQ-QLT-011: чужое досье не раскрывается; доступ по запросу появится позже.
    world = World()
    first = world.register()
    second = world.register("boris@example.ru")
    world.company_for(first)
    assert isinstance(start_company(world.rt, second, LLC_INN), CompanyTaken)


def test_non_member_gets_no_access_to_dossier() -> None:
    world = World()
    owner = world.register()
    stranger = world.register("boris@example.ru")
    company_id = world.company_for(owner)
    assert isinstance(load_dossier(world.rt, stranger, company_id), NoAccess)


def test_worker_loads_registry_facts_into_the_dossier() -> None:
    # REQ-FUN-011, REQ-FUN-012
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    assert loaded(world, user, company_id).registry is SourceState.LOADING
    assert world.run_worker() == 1
    dossier = loaded(world, user, company_id)
    assert dossier.snapshot.find_text(FactCode.LEGAL_NAME) == 'ООО "Ромашка"'
    assert dossier.registry is SourceState.DONE


def test_unknown_company_is_reported_as_not_found() -> None:
    world = World()
    user = world.register()
    world.registry.replies[ENTREPRENEUR_INN.value] = RegistryNotFound(raw="{}")
    company_id = world.company_for(user, ENTREPRENEUR_INN)
    world.run_worker()
    dossier = loaded(world, user, company_id)
    assert dossier.readiness.stop is not None
    assert dossier.readiness.stop.kind is BlockerKind.COMPANY_NOT_FOUND


def test_registry_outage_is_retried_with_growing_pause_and_recovers() -> None:
    # REQ-QLT-015: сбой источника не ломает процесс, запросы повторяются сами.
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    world.registry.unavailable = True
    world.run_worker()
    dossier = loaded(world, user, company_id)
    assert dossier.registry is SourceState.RETRYING
    assert BlockerKind.REGISTRY_UNAVAILABLE in blocker_kinds(dossier)
    assert world.run_worker() == 0  # пауза ещё не прошла
    world.registry.unavailable = False
    world.clock.advance(timedelta(minutes=2))
    assert world.run_worker() == 1
    assert loaded(world, user, company_id).registry is SourceState.DONE


def test_claimed_request_is_not_taken_twice() -> None:
    world = World()
    user = world.register()
    world.company_for(user)
    assert world.run_worker() == 1
    assert world.registry.calls == 1
    assert world.run_worker() == 0


def test_confirmation_needs_registry_data() -> None:
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    assert isinstance(confirm_company(world.rt, user, company_id), NotReady)
    world.run_worker()
    assert isinstance(confirm_company(world.rt, user, company_id), Saved)


def test_stranger_cannot_confirm_company() -> None:
    world = World()
    owner = world.register()
    stranger = world.register("boris@example.ru")
    company_id = world.company_for(owner)
    world.run_worker()
    assert isinstance(confirm_company(world.rt, stranger, company_id), NoAccess)


def test_bureau_is_not_requested_without_consent() -> None:
    # Согласие на запрос в БКИ обязательно до запроса.
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    world.run_worker()
    confirm_company(world.rt, user, company_id)
    world.run_worker()
    assert world.bureau.calls == 0


def test_consent_triggers_bureau_request_and_facts_arrive() -> None:
    # REQ-FUN-011
    world = World()
    user = world.register()
    company_id = world.onboard(user)
    dossier = loaded(world, user, company_id)
    assert dossier.consent is ConsentState.GIVEN
    assert dossier.snapshot.find_int(FactCode.BUREAU_SCORE) == 780


def test_no_credit_history_is_a_result_not_an_error() -> None:
    world = World()
    user = world.register()
    world.bureau.replies[LLC_INN.value] = BureauNoHistory(raw="{}")
    company_id = world.onboard(user)
    dossier = loaded(world, user, company_id)
    assert dossier.snapshot.find_text(FactCode.BUREAU_HISTORY) == HISTORY_NONE
    assert BlockerKind.BUREAU_UNAVAILABLE not in blocker_kinds(dossier)


def test_revoked_consent_removes_bureau_data_from_use() -> None:
    world = World()
    user = world.register()
    company_id = world.onboard(user)
    revoke_bureau_consent(world.rt, user, company_id)
    dossier = loaded(world, user, company_id)
    assert dossier.snapshot.find(FactCode.BUREAU_SCORE) is None
    assert BlockerKind.CONSENT_MISSING in blocker_kinds(dossier)


def test_expired_registry_data_is_refreshed() -> None:
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    world.run_worker()
    world.clock.advance(timedelta(days=31))
    dossier = loaded(world, user, company_id)
    assert dossier.snapshot.find(FactCode.LEGAL_NAME) is None
    refresh_stale_sources(world.rt, dossier)
    assert world.run_worker() == 1
    assert loaded(world, user, company_id).snapshot.find(FactCode.LEGAL_NAME) is not None


def test_bureau_consent_requires_confirmed_company() -> None:
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    assert isinstance(give_bureau_consent(world.rt, user, company_id), NotReady)


# --- предложения и заявка --------------------------------------------------


def test_complete_dossier_is_ready_to_submit() -> None:
    # REQ-FUN-007: данные собраны один раз
    world = World()
    user = world.register()
    dossier = loaded(world, user, world.onboard(user))
    assert dossier.readiness.can_submit


def test_offers_need_revenue() -> None:
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    world.run_worker()
    result = calculate_offers(
        world.rt.products, loaded(world, user, company_id), NEED, world.clock.now().date()
    )
    assert isinstance(result, OffersUnavailable)


def test_offers_are_listed_for_every_product() -> None:
    # REQ-FUN-003, REQ-FUN-013, REQ-FUN-014
    world = World()
    user = world.register()
    dossier = loaded(world, user, world.onboard(user))
    result = calculate_offers(world.rt.products, dossier, NEED, world.clock.now().date())
    assert isinstance(result, OffersView)
    assert len(result.verdicts) == len(world.rt.products)


def test_offers_are_visible_during_registry_outage_but_submission_is_closed() -> None:
    # Решение мейнтейнера: недоступный источник не прячет варианты, но закрывает подачу.
    world = World()
    user = world.register()
    world.registry.unavailable = True
    company_id = world.company_for(user)
    world.run_worker()
    world.fill_finance(user, company_id)
    dossier = loaded(world, user, company_id)
    offers = calculate_offers(world.rt.products, dossier, NEED, world.clock.now().date())
    assert isinstance(offers, OffersView)
    assert not dossier.readiness.can_submit
    result = submit_application(world.rt, user, _submission(world, company_id))
    assert isinstance(result, SubmissionRefused)


def _submission(world: World, company_id: UUID, key: str = "key-1") -> SubmissionRequest:
    return SubmissionRequest(
        company_id=company_id,
        product_code="working-capital",
        need=NEED,
        request_key=key,
    )


def test_submission_creates_application_with_facts_snapshot() -> None:
    # REQ-FUN-006, REQ-FUN-007
    world = World()
    user = world.register()
    company_id = world.onboard(user)
    result = submit_application(world.rt, user, _submission(world, company_id))
    assert isinstance(result, ApplicationCreated)
    assert result.application.snapshot
    assert any(entry.code is FactCode.REVENUE_12M for entry in result.application.snapshot)


def test_resubmission_with_same_key_returns_existing_application() -> None:
    # REQ-QLT-014: повторная отправка не создаёт дубликат.
    world = World()
    user = world.register()
    company_id = world.onboard(user)
    first = submit_application(world.rt, user, _submission(world, company_id))
    second = submit_application(world.rt, user, _submission(world, company_id))
    assert isinstance(first, ApplicationCreated)
    assert isinstance(second, ApplicationExists)
    assert second.application.id == first.application.id
    assert len(world.tables.applications) == 1


def test_submission_is_refused_while_dossier_is_incomplete() -> None:
    # REQ-FUN-009: полнота данных до подачи
    world = World()
    user = world.register()
    company_id = world.company_for(user)
    world.run_worker()
    result = submit_application(world.rt, user, _submission(world, company_id))
    assert isinstance(result, SubmissionRefused)
    assert world.tables.applications == []


def test_unsuitable_product_is_refused_with_reasons() -> None:
    world = World()
    user = world.register()
    company_id = world.onboard(user)
    submission = SubmissionRequest(
        company_id=company_id,
        product_code="overdraft",
        need=NeedRequest(amount=NEED.amount, term=TermMonths(value=36)),
        request_key="key-2",
    )
    result = submit_application(world.rt, user, submission)
    assert isinstance(result, SubmissionRefused)
    assert result.reasons


def test_unknown_product_is_refused() -> None:
    world = World()
    user = world.register()
    company_id = world.onboard(user)
    submission = SubmissionRequest(
        company_id=company_id,
        product_code="nothing",
        need=NEED,
        request_key="key-3",
    )
    assert isinstance(submit_application(world.rt, user, submission), SubmissionRefused)


def test_stranger_cannot_submit_for_a_company() -> None:
    world = World()
    owner = world.register()
    stranger = world.register("boris@example.ru")
    company_id = world.onboard(owner)
    result = submit_application(world.rt, stranger, _submission(world, company_id))
    assert isinstance(result, NoAccess)


def test_director_name_mismatch_blocks_submission() -> None:
    world = World()
    user = world.register()
    world.registry.replies[LLC_INN.value] = llc_record(head_name="Сидоров Иван Петрович")
    company_id = world.onboard(user)
    dossier = loaded(world, user, company_id)
    assert BlockerKind.REPRESENTATIVE_MISMATCH in blocker_kinds(dossier)
    result = submit_application(world.rt, user, _submission(world, company_id))
    assert isinstance(result, SubmissionRefused)


def test_offer_for_good_company_is_suitable() -> None:
    # REQ-FUN-014
    world = World()
    user = world.register()
    dossier = loaded(world, user, world.onboard(user))
    result = calculate_offers(world.rt.products, dossier, NEED, world.clock.now().date())
    assert isinstance(result, OffersView)
    first = next(v for v in result.verdicts if v.product.code == "working-capital")
    assert isinstance(first, Suitable)
