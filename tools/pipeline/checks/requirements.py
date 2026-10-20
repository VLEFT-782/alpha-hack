"""Реестр требований и трассировка «требование → тест».

Формат требования в docs/requirements/*.md:

    ### REQ-ГРУППА-001: Название
    Приоритет: must | should | could
    Статус: draft | approved | dropped
    Источник: откуда взято (документ, страница) или «команда»

    Свободный текст, сценарии, критерии.

Ссылка на требование в тесте или документе — его идентификатор в тексте.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import globs
from ..findings import Finding
from ..policy import Policy

PRIORITIES = ("must", "should", "could")
STATUSES = ("draft", "approved", "dropped")

_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
# Идентификатор: REQ-ГРУППА-001 (сегменты через дефис), затем двоеточие, тире или « - » и название.
_REQ_HEADING = re.compile(r"^(?P<id>REQ-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)(?:\s*[:—–]\s*|\s+-\s+)(?P<title>.+?)\s*$")
_FIELD = re.compile(r"^\s*(?P<key>Приоритет|Статус|Источник)\s*:\s*(?P<value>.*?)\s*$")
_MAX_TEXT = 1_000_000


@dataclass
class Requirement:
    id: str
    title: str
    path: str
    line: int
    priority: str = ""
    status: str = ""
    source: str = ""


@dataclass
class Summary:
    total: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    approved_must: int = 0  # утверждённые обязательные требования групп, которые проверяются тестами
    covered_must: int = 0

    def format(self) -> str:
        statuses = ", ".join(f"{k}: {v}" for k, v in sorted(self.by_status.items())) or "нет"
        return (
            f"требований {self.total} ({statuses}); утверждённых обязательных, проверяемых тестом: "
            f"{self.approved_must}, из них с тестом {self.covered_must}"
        )


def group_of(req_id: str) -> str:
    """REQ-FUN-001 → FUN."""
    parts = req_id.split("-")
    return parts[1] if len(parts) > 1 else ""


def parse(text: str, path: str, policy: Policy) -> tuple[list[Requirement], list[Finding]]:
    severity = policy.trace_severity
    findings: list[Finding] = []
    requirements: list[Requirement] = []
    current: Requirement | None = None
    in_fence = False

    def close() -> None:
        if current is None:
            return
        where = f"{current.path}:{current.line}"
        if current.priority not in PRIORITIES:
            findings.append(Finding(severity, "req-priority", where, f"{current.id}: Приоритет должен быть одним из {PRIORITIES}"))
        if current.status not in STATUSES:
            findings.append(Finding(severity, "req-status", where, f"{current.id}: Статус должен быть одним из {STATUSES}"))
        if not current.source:
            findings.append(Finding(severity, "req-source", where, f"{current.id}: не указан Источник"))
        requirements.append(current)

    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = _HEADING.match(line)
        if heading:
            level, title = len(heading.group(1)), heading.group(2)
            if level <= 3:
                close()
                current = None
            if level == 3:
                req = _REQ_HEADING.match(title)
                if req:
                    if not policy.trace_id_pattern.fullmatch(req.group("id")):
                        findings.append(
                            Finding(severity, "req-id", f"{path}:{number}", f"некорректный идентификатор требования '{req.group('id')}'")
                        )
                    else:
                        current = Requirement(req.group("id"), req.group("title"), path, number)
                elif title.startswith("REQ-"):
                    findings.append(
                        Finding(severity, "req-heading", f"{path}:{number}", "заголовок требования: '### REQ-ГРУППА-001: Название'")
                    )
            continue
        if current is not None:
            match = _FIELD.match(line)
            if match:
                key, value = match.group("key"), match.group("value")
                if key == "Приоритет" and not current.priority:
                    current.priority = value.lower()
                elif key == "Статус" and not current.status:
                    current.status = value.lower()
                elif key == "Источник" and not current.source:
                    current.source = value
    close()
    return requirements, findings


def _read(root: Path, path: str) -> str:
    target = root / path
    try:
        if target.stat().st_size > _MAX_TEXT:
            return ""
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def check(root: Path, paths: list[str], policy: Policy, strict: bool = False) -> tuple[list[Finding], Summary]:
    """strict (релиз) поднимает отсутствие теста до ошибки независимо от политики."""
    findings: list[Finding] = []
    registry: dict[str, Requirement] = {}
    requirement_files = [p for p in paths if globs.match(p, policy.trace_requirements_glob)]
    for path in sorted(requirement_files):
        parsed, problems = parse(_read(root, path), path, policy)
        findings += problems
        for req in parsed:
            if req.id in registry:
                other = registry[req.id]
                findings.append(
                    Finding(policy.trace_severity, "req-duplicate", f"{req.path}:{req.line}", f"{req.id} уже определено в {other.path}:{other.line}")
                )
            else:
                registry[req.id] = req

    skip = set(requirement_files)
    test_refs: dict[str, list[str]] = {}
    other_refs: dict[str, list[str]] = {}
    for path in paths:
        if path in skip:
            continue
        is_test = globs.match_any(path, policy.trace_test_globs) and not globs.match_any(path, policy.trace_test_skip_globs)
        is_doc = globs.match_any(path, policy.trace_reference_globs) and not globs.match_any(path, policy.trace_reference_skip_globs)
        if not (is_test or is_doc):
            continue
        text = _read(root, path)
        for number, line in enumerate(text.splitlines(), start=1):
            for match in policy.trace_id_pattern.finditer(line):
                target = test_refs if is_test else other_refs
                target.setdefault(match.group(0), []).append(f"{path}:{number}")

    for refs, label in ((test_refs, "тесте"), (other_refs, "документе")):
        for req_id, locations in sorted(refs.items()):
            if req_id not in registry:
                findings.append(
                    Finding(policy.trace_severity, "req-dangling", locations[0], f"в {label} упомянуто несуществующее требование {req_id}")
                )

    summary = Summary(total=len(registry))
    uncovered: list[Requirement] = []
    for req in registry.values():
        summary.by_status[req.status or "?"] = summary.by_status.get(req.status or "?", 0) + 1
        if req.status == "approved" and req.priority == "must" and group_of(req.id) in policy.trace_test_required_groups:
            summary.approved_must += 1
            if req.id in test_refs:
                summary.covered_must += 1
            else:
                uncovered.append(req)
    if uncovered:
        # Одна запись на всех: по строке на требование заглушила бы вывод каждого запуска.
        shown = ", ".join(r.id for r in uncovered[:8]) + (f" и ещё {len(uncovered) - 8}" if len(uncovered) > 8 else "")
        severity = "error" if strict else policy.trace_missing_test_severity
        findings.append(
            Finding(
                severity,
                "req-no-test",
                f"{uncovered[0].path}:{uncovered[0].line}",
                f"{len(uncovered)} утверждённых обязательных требований без ссылки в тесте: {shown}",
            )
        )
    return findings, summary


def registry_ids(root: Path, paths: list[str], policy: Policy) -> set[str]:
    """Идентификаторы всех требований реестра (для проверки ссылок из задач)."""
    ids: set[str] = set()
    for path in paths:
        if globs.match(path, policy.trace_requirements_glob):
            parsed, _ = parse(_read(root, path), path, policy)
            ids |= {req.id for req in parsed}
    return ids
