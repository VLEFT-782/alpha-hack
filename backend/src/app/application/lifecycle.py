"""Движение заявки по состояниям: решение в фоне, действия клиента, выдача средств.

Состояния и переходы: docs/architecture/state-machine.md. Каждый переход проверяется по таблице
переходов, сохраняется только если заявку никто не изменил (версия), и записывается в аудит.
"""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from types import MappingProxyType
from uuid import UUID

from app.application.audit import SYSTEM, Actor, AuditDraft, actor_of, write_audit
from app.application.common import find_active_membership
from app.application.policy import active_policy
from app.application.results import NoAccess, Refused
from app.application.runtime import WORKER_NAME, Runtime, WorkerRuntime
from app.domain.audit import AuditAction
from app.domain.base import require, value_object
from app.domain.credit import Application, ApplicationStatus, Product, Terms
from app.domain.dossier import MembershipRole, User
from app.domain.lifecycle import can_move, is_open
from app.domain.policy import PolicyParams
from app.logic.decision import (
    APPROVED_NOTE,
    WAIT_NOTE,
    AutoDecision,
    AutoOutcome,
    decide,
    decision_input,
)
from app.logic.formatting import format_money, format_percent
from app.ports.repositories import DuplicateError, Repositories
from app.ports.services import IdSource

logger = logging.getLogger(__name__)
DECISION_DELAY = timedelta(seconds=3)
DISBURSEMENT_DELAY = timedelta(seconds=5)
BATCH_SIZE = 10
CHANGED_ELSEWHERE = "Заявку только что изменили. Обновите страницу."
WITHDRAWN_NOTE = "Вы отозвали заявку. Можно подать новую."
DECLINED_OFFER_NOTE = "Вы отказались от предложенных условий. Можно подать новую заявку."
SIGNED_NOTE = "Договор подписан. Перечисляем средства на расчётный счёт компании."
DISBURSED_NOTE = "Средства перечислены на расчётный счёт компании. Кредит выдан."
NO_PRODUCT_REASON = "Продукта нет в каталоге: нужно решение специалиста"
OUTCOME_STATUS = MappingProxyType(
    {
        AutoOutcome.APPROVE: ApplicationStatus.APPROVED,
        AutoOutcome.REJECT: ApplicationStatus.REJECTED,
        AutoOutcome.MANUAL: ApplicationStatus.MANUAL_REVIEW,
    }
)
OUTCOME_TEXT = MappingProxyType(
    {
        AutoOutcome.APPROVE: "одобрено автоматически",
        AutoOutcome.REJECT: "отказ автоматически",
        AutoOutcome.MANUAL: "передано специалисту",
    }
)


@value_object
class Moved:
    application: Application


type MoveResult = Moved | Refused | NoAccess


@value_object
class Change:
    """Переход заявки: было, стало и запись для журнала."""

    before: Application
    after: Application
    audit: AuditDraft

    def __post_init__(self) -> None:
        require(self.before.id == self.after.id, "Переход меняет одну и ту же заявку")
        require(self.after.version == self.before.version + 1, "Каждое изменение повышает версию")


def advance(application: Application, now: datetime) -> Application:
    """Следующая версия заявки; остальные поля меняет вызывающий через `replace`."""
    return replace(application, version=application.version + 1, updated_at=now)


def terms_text(terms: Terms) -> str:
    return (
        f"{format_money(terms.amount)} на {terms.term.value} мес., "
        f"ставка {format_percent(terms.annual_rate)}, "
        f"платёж {format_money(terms.monthly_payment)} в месяц"
    )


def commit(repos: Repositories, ids: IdSource, actor: Actor, change: Change) -> bool:
    """Сохраняет переход, если он разрешён этому исполнителю и заявку никто не опередил."""
    before, after = change.before, change.after
    moved = after.status is not before.status
    if moved and not can_move(before.status, after.status, actor.kind):
        return False
    if not repos.applications.save(after, before.version):
        return False
    audit = replace(change.audit, application_id=after.id, company_id=after.company_id)
    if moved:
        audit = replace(audit, from_status=before.status.value, to_status=after.status.value)
    write_audit(repos, ids, after.updated_at, actor, audit)
    return True


def _find_product(products: tuple[Product, ...], code: str) -> Product | None:
    return next((product for product in products if product.code == code), None)


def _to_review(reason: str) -> AutoDecision:
    return AutoDecision(
        outcome=AutoOutcome.MANUAL,
        probability=None,
        client_note=WAIT_NOTE,
        bank_reasons=(reason,),
    )


def _auto_decision(
    application: Application, product: Product | None, policy: PolicyParams, *, extended: bool
) -> AutoDecision:
    if not extended:
        return _to_review(NO_AUTO_DECISIONS)
    if product is None:
        return _to_review(NO_PRODUCT_REASON)
    return decide(decision_input(application, product, policy))


def _decide(rt: WorkerRuntime, repos: Repositories, application: Application) -> bool:
    product = _find_product(rt.products, application.product_code)
    policy = active_policy(repos)
    decision = _auto_decision(application, product, policy.params, extended=rt.extended_process)
    if not rt.extended_process:
        return _send_to_review(rt, repos, application, decision)
    after = replace(
        advance(application, rt.clock.now()),
        status=OUTCOME_STATUS[decision.outcome],
        probability=decision.probability,
        client_note=decision.client_note,
        decision_terms=application.terms,
    )
    chance = "не рассчитана" if decision.probability is None else f"{decision.probability}%"
    summary = (
        f"Автоматическое решение: {OUTCOME_TEXT[decision.outcome]}. "
        f"Оценка риска {application.risk_points}, вероятность одобрения {chance}"
    )
    audit = AuditDraft(
        action=AuditAction.AUTO_DECISION,
        summary=summary,
        reason="; ".join(decision.bank_reasons),
        rules_version=policy.label,
    )
    return commit(repos, rt.ids, SYSTEM, Change(before=application, after=after, audit=audit))


def _send_to_review(
    rt: WorkerRuntime, repos: Repositories, application: Application, decision: AutoDecision
) -> bool:
    """Согласованный MVP: автоматических решений нет, каждая заявка идёт в очередь специалиста."""
    after = replace(
        advance(application, rt.clock.now()),
        status=ApplicationStatus.MANUAL_REVIEW,
        probability=None,
        client_note=decision.client_note,
    )
    summary = f"Заявка передана специалисту. Оценка риска {application.risk_points}"
    audit = AuditDraft(
        action=AuditAction.SENT_TO_REVIEW, summary=summary, reason="; ".join(decision.bank_reasons)
    )
    return commit(repos, rt.ids, SYSTEM, Change(before=application, after=after, audit=audit))


def _disburse(rt: WorkerRuntime, repos: Repositories, application: Application) -> bool:
    after = replace(
        advance(application, rt.clock.now()),
        status=ApplicationStatus.DISBURSED,
        client_note=DISBURSED_NOTE,
    )
    summary = f"Средства перечислены (смоделировано): {format_money(application.amount)}"
    audit = AuditDraft(action=AuditAction.DISBURSED, summary=summary)
    return commit(repos, rt.ids, SYSTEM, Change(before=application, after=after, audit=audit))


type Step = Callable[[WorkerRuntime, Repositories, Application], bool]
FAILED_REASON = "Автоматическое решение не удалось рассчитать: нужно решение специалиста"
NO_AUTO_DECISIONS = "Автоматических решений нет: каждую заявку рассматривает специалист"
EXTENDED_ONLY = "Эта возможность входит в расширенный режим процесса и сейчас выключена"


def _one(rt: WorkerRuntime, status: ApplicationStatus, delay: timedelta, step: Step) -> UUID | None:
    """Одна заявка в своей транзакции: сбой одной не откатывает и не задерживает остальные."""
    with rt.storage.transaction() as repos:
        due = repos.applications.claim_due(status, rt.clock.now() - delay, 1)
        if not due:
            return None
        step(rt, repos, due[0])
        return due[0].id


def _to_specialist(rt: WorkerRuntime, application_id: UUID) -> None:
    """Если правила не смогли посчитать решение, заявка не застревает: её решает человек."""
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None or application.status is not ApplicationStatus.IN_PROCESSING:
            return
        after = replace(
            advance(application, rt.clock.now()),
            status=ApplicationStatus.MANUAL_REVIEW,
            client_note=WAIT_NOTE,
        )
        audit = AuditDraft(
            action=AuditAction.AUTO_DECISION,
            summary="Автоматическое решение: передано специалисту",
            reason=FAILED_REASON,
        )
        commit(repos, rt.ids, SYSTEM, Change(before=application, after=after, audit=audit))


def _claimed_id(rt: WorkerRuntime) -> UUID | None:
    with rt.storage.transaction() as repos:
        due = repos.applications.claim_due(
            ApplicationStatus.IN_PROCESSING, rt.clock.now() - DECISION_DELAY, 1
        )
    return due[0].id if due else None


def _decide_next(rt: WorkerRuntime) -> bool:
    try:
        return _one(rt, ApplicationStatus.IN_PROCESSING, DECISION_DELAY, _decide) is not None
    except Exception:
        logger.exception("Автоматическое решение не рассчитано, заявка передана специалисту")
        failed = _claimed_id(rt)
        if failed is None:
            return False
        _to_specialist(rt, failed)
        return True


def _disburse_next(rt: WorkerRuntime) -> bool:
    try:
        return _one(rt, ApplicationStatus.SIGNED, DISBURSEMENT_DELAY, _disburse) is not None
    except Exception:
        logger.exception("Выдача не выполнена, повторим на следующем такте")
        return False


def _hand_over(rt: WorkerRuntime, repos: Repositories, application: Application) -> bool:
    minutes = int(rt.ops.stuck_processing.total_seconds() // 60)
    after = replace(
        advance(application, rt.clock.now()),
        status=ApplicationStatus.MANUAL_REVIEW,
        probability=None,
        client_note=WAIT_NOTE,
    )
    audit = AuditDraft(
        action=AuditAction.STUCK_HANDED_OVER,
        summary="Заявка передана специалисту: система не обработала её вовремя",
        reason=f"Заявка не обработана автоматически за {minutes} мин.",
    )
    return commit(repos, rt.ids, SYSTEM, Change(before=application, after=after, audit=audit))


def _watchdog_may_act(rt: WorkerRuntime, repos: Repositories) -> bool:
    """Сторож действует, только если фон работает непрерывно дольше порога и не на паузе."""
    beat = repos.heartbeats.find(WORKER_NAME)
    if beat is None or beat.paused:
        return False
    return rt.clock.now() - beat.started_at >= rt.ops.stuck_processing


def watchdog(rt: WorkerRuntime) -> int:
    """Передаёт специалисту заявки, которые слишком долго «В обработке» (ADR-0020)."""
    handed = 0
    for _ in range(BATCH_SIZE):
        with rt.storage.transaction() as repos:
            if not _watchdog_may_act(rt, repos):
                return handed
            before = rt.clock.now() - rt.ops.stuck_processing
            due = repos.applications.claim_due(ApplicationStatus.IN_PROCESSING, before, 1)
            if not due or not _hand_over(rt, repos, due[0]):
                return handed
            handed += 1
    return handed


def _drain(step: Callable[[WorkerRuntime], bool], rt: WorkerRuntime) -> int:
    """Выполняет шаг, пока есть работа, но не больше `BATCH_SIZE` раз за такт: пустой опрос один."""
    done = 0
    while done < BATCH_SIZE and step(rt):
        done += 1
    return done


def process_applications(rt: WorkerRuntime) -> int:
    """Фоновый шаг: решение по новым заявкам и выдача по подписанным. Возвращает число переходов."""
    decided = _drain(_decide_next, rt)
    paid = _drain(_disburse_next, rt)
    return decided + paid + watchdog(rt)


@value_object
class ClientMove:
    """Действие клиента над заявкой: в какое состояние и что записать."""

    target: ApplicationStatus
    action: AuditAction
    summary: str
    note: str
    take_offer: bool = False


def _owned(repos: Repositories, user: User, application_id: UUID) -> Application | None:
    application = repos.applications.find_by_id(application_id)
    if application is None:
        return None
    membership = find_active_membership(repos, user.id, application.company_id)
    if membership is None or membership.role is not MembershipRole.OWNER:
        return None
    return application


def _client_after(application: Application, move: ClientMove, now: datetime) -> Application:
    base = advance(application, now)
    if move.take_offer and application.offer is not None:
        offer = application.offer
        base = replace(
            base,
            amount=offer.amount,
            term=offer.term,
            annual_rate=offer.annual_rate,
            monthly_payment=offer.monthly_payment,
        )
    return replace(base, status=move.target, client_note=move.note, offer=None, assignee_id=None)


OFFER_CLOSED = "Предложение банка уже закрыто: условия приняты, отклонены или не предлагались"


def _early_result(
    rt: Runtime, application: Application, move: ClientMove, actor: Actor
) -> MoveResult | None:
    """Повтор уже выполненного действия не ошибка; недопустимый переход отклоняется."""
    if application.status is move.target:
        return Moved(application=application)
    allowed = can_move(application.status, move.target, actor.kind)
    if not allowed or not is_open(application.status, extended=rt.extended_process):
        return Refused(reason="Сейчас это действие недоступно")
    return None


OTHER_OPEN_APPLICATION = (
    "По этому продукту уже есть другая заявка в работе: завершите или отзовите её"
)


def _client_move(rt: Runtime, user: User, application_id: UUID, move: ClientMove) -> MoveResult:
    try:
        return _client_move_in_transaction(rt, user, application_id, move)
    except DuplicateError:
        return Refused(reason=OTHER_OPEN_APPLICATION)


def _client_move_in_transaction(
    rt: Runtime, user: User, application_id: UUID, move: ClientMove
) -> MoveResult:
    with rt.storage.transaction() as repos:
        application = _owned(repos, user, application_id)
        if application is None:
            return NoAccess()
        actor = actor_of(user)
        early = _early_result(rt, application, move, actor)
        if early is not None:
            return early
        after = _client_after(application, move, rt.clock.now())
        audit = AuditDraft(action=move.action, summary=move.summary)
        if not commit(repos, rt.ids, actor, Change(before=application, after=after, audit=audit)):
            return Refused(reason=CHANGED_ELSEWHERE)
    return Moved(application=after)


def withdraw_application(
    rt: Runtime, user: User, application_id: UUID, *, summary: str = "Клиент отозвал заявку"
) -> MoveResult:
    move = ClientMove(
        target=ApplicationStatus.WITHDRAWN,
        action=AuditAction.WITHDRAWN,
        summary=summary,
        note=WITHDRAWN_NOTE,
    )
    return _client_move(rt, user, application_id, move)


def decline_counter_offer(rt: Runtime, user: User, application_id: UUID) -> MoveResult:
    with rt.storage.transaction() as repos:
        application = _owned(repos, user, application_id)
    if application is None:
        return NoAccess()
    if application.status is not ApplicationStatus.COUNTER_OFFER:
        return Refused(reason=OFFER_CLOSED)
    move = ClientMove(
        target=ApplicationStatus.WITHDRAWN,
        action=AuditAction.WITHDRAWN,
        summary="Клиент отказался от предложенных банком условий",
        note=DECLINED_OFFER_NOTE,
    )
    return _client_move(rt, user, application_id, move)


def accept_counter_offer(rt: Runtime, user: User, application_id: UUID) -> MoveResult:
    with rt.storage.transaction() as repos:
        application = _owned(repos, user, application_id)
    if application is None:
        return NoAccess()
    if application.offer is None:
        return Refused(reason=OFFER_CLOSED)
    move = ClientMove(
        target=ApplicationStatus.APPROVED,
        action=AuditAction.COUNTER_ACCEPTED,
        summary=f"Клиент принял условия банка: {terms_text(application.offer)}",
        note=APPROVED_NOTE,
        take_offer=True,
    )
    return _client_move(rt, user, application_id, move)


@value_object
class Acknowledgement:
    """Отметка клиента «ознакомлен с условиями договора»: без неё подписать нельзя."""

    read_terms: bool


def sign_contract(
    rt: Runtime, user: User, application_id: UUID, acknowledgement: Acknowledgement
) -> MoveResult:
    if not rt.extended_process:
        return Refused(reason=EXTENDED_ONLY)
    if not acknowledgement.read_terms:
        return Refused(reason="Подтвердите, что ознакомились с условиями договора")
    move = ClientMove(
        target=ApplicationStatus.SIGNED,
        action=AuditAction.SIGNED,
        summary="Договор подписан простой электронной подписью (смоделировано)",
        note=SIGNED_NOTE,
    )
    return _client_move(rt, user, application_id, move)
