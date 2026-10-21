from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from app.domain.base import value_object
from app.domain.facts import Fact, FactCode, FactDraft, definition_of
from app.domain.money import Money


@value_object
class Snapshot:
    """Действующие факты компании на момент времени: по одному на параметр."""

    facts: tuple[Fact, ...]
    stale: tuple[FactCode, ...]
    built_at: datetime

    def find(self, code: FactCode) -> Fact | None:
        return next((fact for fact in self.facts if fact.code is code), None)

    def find_text(self, code: FactCode) -> str | None:
        fact = self.find(code)
        return fact.value if fact is not None and isinstance(fact.value, str) else None

    def find_int(self, code: FactCode) -> int | None:
        fact = self.find(code)
        if fact is None or isinstance(fact.value, bool) or not isinstance(fact.value, int):
            return None
        return fact.value

    def find_bool(self, code: FactCode) -> bool | None:
        fact = self.find(code)
        return fact.value if fact is not None and isinstance(fact.value, bool) else None

    def find_money(self, code: FactCode) -> Money | None:
        text = self.find_text(code)
        return Money(amount=Decimal(text)) if text is not None else None

    def find_date(self, code: FactCode) -> date | None:
        text = self.find_text(code)
        return date.fromisoformat(text) if text is not None else None


def _is_current(fact: Fact, now: datetime) -> bool:
    return fact.expires_at is None or fact.expires_at > now


def build_snapshot(facts: tuple[Fact, ...], now: datetime) -> Snapshot:
    """По параметру берётся самый доверенный непросроченный факт, при равенстве самый новый."""
    best: dict[FactCode, Fact] = {}
    for fact in facts:
        if not _is_current(fact, now):
            continue
        known = best.get(fact.code)
        if known is None or (fact.trust, fact.obtained_at) > (known.trust, known.obtained_at):
            best[fact.code] = fact
    stale = sorted({fact.code for fact in facts} - best.keys())
    return Snapshot(
        facts=tuple(sorted(best.values(), key=lambda fact: fact.code.value)),
        stale=tuple(stale),
        built_at=now,
    )


def to_fact(draft: FactDraft, fact_id: UUID, company_id: UUID, now: datetime) -> Fact:
    ttl_days = definition_of(draft.code).ttl_days
    expires_at = now + timedelta(days=ttl_days) if ttl_days is not None else None
    return Fact(
        id=fact_id,
        company_id=company_id,
        code=draft.code,
        value=draft.value,
        source=draft.source,
        trust=draft.trust,
        obtained_at=now,
        expires_at=expires_at,
        author_user_id=draft.author_user_id,
    )
