"""Запрет подписей и атрибуции ИИ в сообщениях коммитов и описаниях PR."""
from __future__ import annotations

from ..findings import Finding
from ..policy import Policy


def check_text(text: str, location: str, policy: Policy) -> list[Finding]:
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        if any(pattern.search(line) for pattern in policy.attribution_patterns):
            findings.append(
                Finding(
                    policy.attribution_severity,
                    "attribution",
                    f"{location}:{number}",
                    "подписи и атрибуция ИИ запрещены в сообщениях коммитов и описаниях PR",
                )
            )
    return findings
