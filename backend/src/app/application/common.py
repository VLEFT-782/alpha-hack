from datetime import datetime
from uuid import UUID

from app.domain.dossier import Membership, RequestStatus, SourceRequest
from app.domain.facts import FactDraft, SourceKind
from app.logic.snapshot import to_fact
from app.ports.repositories import Repositories
from app.ports.services import IdSource


def find_active_membership(
    repos: Repositories, user_id: UUID, company_id: UUID
) -> Membership | None:
    membership = repos.companies.find_membership(user_id, company_id)
    return membership if membership is not None and membership.is_active else None


def append_facts(
    repos: Repositories,
    ids: IdSource,
    company_id: UUID,
    drafts: tuple[FactDraft, ...],
    now: datetime,
) -> None:
    facts = tuple(to_fact(draft, ids.new_id(), company_id, now) for draft in drafts)
    repos.facts.add_all(facts)


def enqueue_request(
    repos: Repositories,
    ids: IdSource,
    company_id: UUID,
    source: SourceKind,
    now: datetime,
) -> None:
    """Ставит запрос к источнику в очередь, если такой уже не ждёт выполнения."""
    latest = repos.requests.find_latest(company_id, source)
    if latest is not None and latest.is_open:
        return
    repos.requests.add(
        SourceRequest(
            id=ids.new_id(),
            company_id=company_id,
            source=source,
            status=RequestStatus.PENDING,
            attempts=0,
            next_attempt_at=now,
            created_at=now,
        )
    )
