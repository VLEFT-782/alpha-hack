"""Имя ветки."""
from __future__ import annotations

from ..findings import Finding
from ..policy import Policy


def check_name(name: str, policy: Policy) -> list[Finding]:
    if name in ("", "HEAD"):  # detached HEAD, имя проверять нечего
        return []
    if policy.branch_pattern.match(name):
        return []
    return [
        Finding(
            policy.branch_severity,
            "branch-name",
            name,
            "имя ветки должно быть 'тип/короткое-описание' (feat, fix, docs, chore, refactor, test, ci) или main",
        )
    ]
