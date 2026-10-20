"""Быстрый поиск секретов по шаблонам. Значение секрета никогда не выводится."""
from __future__ import annotations

from ..findings import Finding
from ..policy import Policy

_MAX_LINE = 20_000
_BINARY_PROBE = 8192


def _is_placeholder(value: str, policy: Policy) -> bool:
    lowered = value.lower()
    return any(marker in lowered for marker in policy.secrets_markers)


def scan(data: bytes, location: str, policy: Policy) -> list[Finding]:
    if b"\0" in data[:_BINARY_PROBE]:
        return []
    findings = []
    text = data.decode("utf-8", errors="replace")
    for number, line in enumerate(text.splitlines(), start=1):
        if policy.secrets_waiver in line:
            continue
        line = line[:_MAX_LINE]
        for rule in policy.secrets_rules:
            match = rule.regex.search(line)
            if not match:
                continue
            if rule.allow_placeholders and _is_placeholder(match.group(0), policy):
                continue
            findings.append(
                Finding(
                    rule.severity,
                    f"secret:{rule.name}",
                    f"{location}:{number}",
                    "похоже на секрет (значение скрыто). Если это заглушка, уберите значение или добавьте пометку-исключение",
                )
            )
    return findings
