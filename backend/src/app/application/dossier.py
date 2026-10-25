from types import MappingProxyType
from uuid import UUID

from app.application.common import enqueue_request, find_active_membership
from app.application.results import NoAccess
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.dossier import (
    Company,
    Consent,
    ConsentKind,
    Membership,
    MembershipRole,
    RequestStatus,
    SourceRequest,
    User,
)
from app.domain.facts import Fact, FactCode, SourceKind
from app.domain.lifecycle import is_open
from app.logic.capacity import used_weight
from app.logic.readiness import (
    ConsentState,
    DossierState,
    Readiness,
    SourceState,
    assess_readiness,
)
from app.logic.snapshot import Snapshot, build_snapshot

_SOURCE_STATE = MappingProxyType(
    {
        RequestStatus.PENDING: SourceState.LOADING,
        RequestStatus.RETRYING: SourceState.RETRYING,
        RequestStatus.DONE: SourceState.DONE,
        RequestStatus.NOT_FOUND: SourceState.NOT_FOUND,
    }
)


@value_object
class Dossier:
    """Досье компании глазами пользователя: действующие факты и что мешает подать заявку."""

    company: Company
    membership: Membership
    snapshot: Snapshot
    readiness: Readiness
    registry: SourceState
    bureau: SourceState
    consent: ConsentState
    has_open_application: bool = False
    open_product_codes: frozenset[str] = frozenset()
    used_capacity: int = 0

    @property
    def is_owner(self) -> bool:
        return self.membership.role is MembershipRole.OWNER


def source_state(request: SourceRequest | None) -> SourceState:
    return SourceState.NOT_REQUESTED if request is None else _SOURCE_STATE[request.status]


def consent_state(consents: tuple[Consent, ...]) -> ConsentState:
    if not consents:
        return ConsentState.NOT_ASKED
    latest = max(consents, key=lambda consent: consent.decided_at)
    return ConsentState.GIVEN if latest.is_active else ConsentState.DECLINED


def usable_facts(facts: tuple[Fact, ...], consent: ConsentState) -> tuple[Fact, ...]:
    """Данные БКИ используются, только пока действует согласие клиента."""
    if consent is ConsentState.GIVEN:
        return facts
    return tuple(fact for fact in facts if fact.source is not SourceKind.BUREAU)


def load_dossier(rt: Runtime, user: User, company_id: UUID) -> Dossier | NoAccess:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        membership = find_active_membership(repos, user.id, company_id)
        company = repos.companies.find_by_id(company_id)
        if membership is None or company is None:
            return NoAccess()
        facts = repos.facts.list_for_company(company_id)
        owner_id = _owner_id(repos.companies.list_members(company_id)) or user.id
        consents = repos.consents.list_for(owner_id, company_id, ConsentKind.CREDIT_BUREAU)
        applications = repos.applications.list_for_company(company_id)
        registry = source_state(repos.requests.find_latest(company_id, SourceKind.REGISTRY))
        bureau = source_state(repos.requests.find_latest(company_id, SourceKind.BUREAU))
    consent = consent_state(consents)
    snapshot = build_snapshot(usable_facts(facts, consent), now)
    state = DossierState(
        snapshot=snapshot,
        user_name=user.name,
        registry=registry,
        bureau=bureau,
        consent=consent,
    )
    open_products = frozenset(
        a.product_code for a in applications if is_open(a.status, extended=rt.extended_process)
    )
    return Dossier(
        company=company,
        membership=membership,
        snapshot=snapshot,
        readiness=assess_readiness(state),
        registry=registry,
        bureau=bureau,
        consent=consent,
        has_open_application=bool(open_products),
        open_product_codes=open_products,
        used_capacity=used_weight(((a.product_code, a.status) for a in applications), rt.products),
    )


def _owner_id(members: tuple[Membership, ...]) -> UUID | None:
    """Согласие на запрос в БКИ даёт владелец компании: оно действует для всех участников."""
    owner = next(
        (m for m in members if m.role is MembershipRole.OWNER and m.is_active),
        None,
    )
    return owner.user_id if owner is not None else None


def refresh_stale_sources(rt: Runtime, dossier: Dossier) -> None:
    """Если срок годности данных источника истёк и новый запрос не идёт, ставит его в очередь."""
    stale = set(dossier.snapshot.stale)
    sources = []
    if FactCode.REGISTRY_STATUS in stale and dossier.registry is SourceState.DONE:
        sources.append(SourceKind.REGISTRY)
    bureau_stale = FactCode.BUREAU_HISTORY in stale and dossier.bureau is SourceState.DONE
    if bureau_stale and dossier.consent is ConsentState.GIVEN:
        sources.append(SourceKind.BUREAU)
    if not sources:
        return
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        for source in sources:
            enqueue_request(repos, rt.ids, dossier.company.id, source, now)
