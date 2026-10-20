"""Формат заголовка коммита: тип(область): описание."""
from __future__ import annotations

from ..findings import ERROR, Finding
from ..policy import Policy


def subject_of(message: str) -> str:
    for line in message.splitlines():
        if line.strip() and not line.startswith("#"):
            return line.rstrip()
    return ""


def check_message(message: str, location: str, policy: Policy) -> list[Finding]:
    subject = subject_of(message)
    if not subject:
        return [Finding(ERROR, "commit-empty", location, "пустое сообщение коммита")]
    if subject.startswith(policy.commit_skip_prefixes):
        return []
    findings = []
    if not policy.commit_subject.match(subject):
        findings.append(
            Finding(
                policy.commit_severity,
                "commit-format",
                location,
                "заголовок должен иметь вид 'тип(область): описание', например 'feat(api): добавлен скоринг'",
            )
        )
    if len(subject) > policy.commit_max_subject:
        findings.append(
            Finding(
                policy.commit_severity,
                "commit-length",
                location,
                f"заголовок длиннее {policy.commit_max_subject} символов",
            )
        )
    return findings
