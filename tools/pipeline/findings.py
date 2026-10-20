"""Результат проверки: одна находка."""
from __future__ import annotations

from dataclasses import dataclass

ERROR = "error"
WARN = "warn"
SEVERITIES = (ERROR, WARN)


@dataclass(frozen=True)
class Finding:
    severity: str
    rule: str
    location: str
    message: str

    def format(self) -> str:
        return f"{self.severity.upper():5} {self.rule:<22} {self.location}: {self.message}"


def count(findings: list[Finding], severity: str) -> int:
    return sum(1 for f in findings if f.severity == severity)
