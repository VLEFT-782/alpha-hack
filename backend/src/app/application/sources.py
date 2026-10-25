from dataclasses import replace
from datetime import timedelta

from app.application.common import append_facts
from app.application.runtime import WorkerRuntime
from app.domain.base import value_object
from app.domain.dossier import RequestStatus, SourceRequest, SourceResponse
from app.domain.facts import (
    HISTORY_NONE,
    HISTORY_PRESENT,
    FactCode,
    FactDraft,
    SourceKind,
    Trust,
)
from app.domain.identity import Inn
from app.ports.services import (
    BureauFound,
    BureauRecord,
    RegistryFound,
    RegistryRecord,
    SourceUnavailableError,
)

LEASE = timedelta(seconds=30)
BATCH_SIZE = 10
BACKOFF_BASE_SECONDS = 2
BACKOFF_MAX_SECONDS = 60
UNAVAILABLE_NOTE = "Источник недоступен"


@value_object
class FetchOutcome:
    status: RequestStatus
    drafts: tuple[FactDraft, ...]
    raw: str


def _verified(code: FactCode, value: str | int, source: SourceKind) -> FactDraft:
    return FactDraft(code=code, value=value, source=source, trust=Trust.VERIFIED)


def registry_drafts(record: RegistryRecord) -> tuple[FactDraft, ...]:
    source = SourceKind.REGISTRY
    values = (
        (FactCode.LEGAL_NAME, record.legal_name),
        (FactCode.REGISTRY_STATUS, record.status),
        (FactCode.REGISTRATION_DATE, record.registration_date.isoformat()),
        (FactCode.MAIN_OKVED, record.main_okved),
        (FactCode.LEGAL_ADDRESS_CITY, record.city),
        (FactCode.REGISTRY_HEAD_NAME, record.head_name),
    )
    # Публичный поиск ФНС не отдаёт ОКВЭД: пустое значение факта не создаёт.
    return tuple(_verified(code, value, source) for code, value in values if value)


def bureau_drafts(record: BureauRecord) -> tuple[FactDraft, ...]:
    source = SourceKind.BUREAU
    return (
        _verified(FactCode.BUREAU_HISTORY, HISTORY_PRESENT, source),
        _verified(FactCode.BUREAU_SCORE, record.score, source),
        _verified(FactCode.BUREAU_DELINQUENCIES_12M, record.delinquencies_12m, source),
        _verified(FactCode.BUREAU_MONTHLY_PAYMENTS, record.monthly_payments.text(), source),
        _verified(FactCode.BUREAU_DEBT_BALANCE, record.debt_balance.text(), source),
    )


def _fetch_registry(rt: WorkerRuntime, inn: Inn) -> FetchOutcome:
    reply = rt.registry.fetch(inn)
    if isinstance(reply, RegistryFound):
        return FetchOutcome(
            status=RequestStatus.DONE, drafts=registry_drafts(reply.record), raw=reply.raw
        )
    return FetchOutcome(status=RequestStatus.NOT_FOUND, drafts=(), raw=reply.raw)


def _fetch_bureau(rt: WorkerRuntime, inn: Inn) -> FetchOutcome:
    reply = rt.bureau.fetch(inn)
    if isinstance(reply, BureauFound):
        return FetchOutcome(
            status=RequestStatus.DONE, drafts=bureau_drafts(reply.record), raw=reply.raw
        )
    none = _verified(FactCode.BUREAU_HISTORY, HISTORY_NONE, SourceKind.BUREAU)
    return FetchOutcome(status=RequestStatus.DONE, drafts=(none,), raw=reply.raw)


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(BACKOFF_BASE_SECONDS**attempts, BACKOFF_MAX_SECONDS))


def _retry_later(rt: WorkerRuntime, request: SourceRequest) -> None:
    now = rt.clock.now()
    attempts = request.attempts + 1
    waiting = replace(
        request,
        status=RequestStatus.RETRYING,
        attempts=attempts,
        next_attempt_at=now + _backoff(attempts),
        last_error=UNAVAILABLE_NOTE,
    )
    with rt.storage.transaction() as repos:
        repos.requests.save(waiting)


def _store(rt: WorkerRuntime, request: SourceRequest, outcome: FetchOutcome) -> None:
    now = rt.clock.now()
    finished = replace(
        request,
        status=outcome.status,
        attempts=request.attempts + 1,
        last_error=None,
    )
    with rt.storage.transaction() as repos:
        repos.responses.add(
            SourceResponse(
                id=rt.ids.new_id(),
                company_id=request.company_id,
                request_id=request.id,
                source=request.source,
                obtained_at=now,
                payload=outcome.raw,
            )
        )
        append_facts(repos, rt.ids, request.company_id, outcome.drafts, now)
        repos.requests.save(finished)


def _note_call(rt: WorkerRuntime, request: SourceRequest, *, ok: bool) -> None:
    """Страница системы показывает, как отвечают источники: учёт в памяти процесса."""
    if rt.monitor is not None:
        rt.monitor.record(request.source, rt.clock.now(), ok=ok)


def _process(rt: WorkerRuntime, request: SourceRequest) -> None:
    with rt.storage.transaction() as repos:
        company = repos.companies.find_by_id(request.company_id)
    if company is None:
        return
    try:
        if request.source is SourceKind.REGISTRY:
            outcome = _fetch_registry(rt, company.inn)
        else:
            outcome = _fetch_bureau(rt, company.inn)
    except SourceUnavailableError:
        _note_call(rt, request, ok=False)
        _retry_later(rt, request)
        return
    _note_call(rt, request, ok=True)
    _store(rt, request, outcome)


def process_due_requests(rt: WorkerRuntime) -> int:
    """Выполняет готовые запросы к источникам; возвращает, сколько обработано."""
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        due = repos.requests.claim_due(now, now + LEASE, BATCH_SIZE)
    for request in due:
        _process(rt, request)
    return len(due)
