"""Журналы и решения только дополняются: нельзя удалять и переписывать прошлые записи."""
from __future__ import annotations

from pathlib import Path

from .. import gitutil, globs
from ..findings import Finding
from ..policy import Policy


def _zero(sha: str) -> bool:
    return bool(sha) and set(sha) == {"0"}


def check_range(root: Path, rev_range: str, policy: Policy) -> list[Finding]:
    base, sep, _ = rev_range.partition("..")
    if sep and _zero(base):  # первый пуш: всё добавлено, переписывать нечего
        return []
    findings: list[Finding] = []
    for status, path in gitutil.diff_name_status(root, rev_range):
        if not globs.match_any(path, policy.append_only_paths):
            continue
        if status.startswith("A"):
            continue
        if status.startswith("D"):
            findings.append(
                Finding(policy.append_only_severity, "append-only-delete", path, "записи нельзя удалять; пометьте как замещённую новой")
            )
            continue
        for line in gitutil.removed_lines(root, rev_range, path):
            if not any(pattern.search(line) for pattern in policy.append_only_allowed_removed):
                findings.append(
                    Finding(
                        policy.append_only_severity,
                        "append-only-edit",
                        path,
                        "изменена или удалена существующая строка; разрешено только добавлять (кроме смены статуса)",
                    )
                )
                break
    return findings
