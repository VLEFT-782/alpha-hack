"""Уровни риска изменений по путям."""
from __future__ import annotations

from collections.abc import Iterable

from . import globs
from .policy import TIERS, Policy

_ORDER = {tier: index for index, tier in enumerate(TIERS)}


def tier_of(path: str, policy: Policy) -> str:
    """Самый высокий уровень среди подходящих правил, иначе уровень по умолчанию."""
    matched = [rule.tier for rule in policy.risk_rules if globs.match_any(path, rule.paths)]
    if not matched:
        return policy.risk_default
    return max(matched, key=_ORDER.__getitem__)


def overall(paths: Iterable[str], policy: Policy) -> str:
    """Уровень изменения = максимум по файлам. Пустое изменение считается низким."""
    tiers = [tier_of(path, policy) for path in paths]
    if not tiers:
        return TIERS[0]
    return max(tiers, key=_ORDER.__getitem__)
