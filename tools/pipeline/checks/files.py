"""Запрещённые имена файлов и слишком большие файлы."""
from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath

from ..findings import Finding
from ..policy import Policy


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def check_file(path: str, size: int, policy: Policy) -> list[Finding]:
    name = PurePosixPath(path).name
    findings = []
    if not _matches(name, policy.files_allowed) and _matches(name, policy.files_forbidden):
        findings.append(
            Finding(
                policy.files_severity,
                "forbidden-file",
                path,
                "файлы с секретами и ключами не попадают в репозиторий (для примера используйте .env.example)",
            )
        )
    if size > policy.files_max_bytes:
        limit_mb = policy.files_max_bytes // (1024 * 1024)
        findings.append(
            Finding(
                policy.files_severity,
                "file-size",
                path,
                f"файл больше {limit_mb} МБ ({size} байт)",
            )
        )
    return findings
