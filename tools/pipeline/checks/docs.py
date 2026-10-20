"""Проверки документации: шапки, номера решений (ADR), относительные ссылки."""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from .. import frontmatter, globs
from ..findings import Finding
from ..policy import Policy

# Решения лежат здесь; их имя начинается с номера, а id совпадает с номером.
ADR_GLOB = "docs/decisions/*.md"

_ADR_NAME = re.compile(r"^(\d{4})-")
JOURNAL_GLOB = "docs/journal/*.md"
_JOURNAL_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-[\w-]+)?\.md$")
_LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_INLINE_CODE = re.compile(r"`[^`\n]*`")


def check_front_matter(texts: dict[str, str], policy: Policy) -> list[Finding]:
    findings: list[Finding] = []
    adr_ids: dict[str, str] = {}
    for path in sorted(texts):
        for rule in policy.docs_front_matter:
            if not globs.match(path, rule.glob):
                continue
            header, _ = frontmatter.parse(texts[path])
            if header is None:
                findings.append(Finding(policy.docs_severity, "front-matter", path, "нет шапки (--- ключ: значение ---)"))
                continue
            missing = [key for key in rule.required if not header.get(key)]
            if missing:
                findings.append(
                    Finding(policy.docs_severity, "front-matter", path, f"в шапке не хватает полей: {', '.join(missing)}")
                )
        if globs.match(path, ADR_GLOB):
            findings += _check_adr(path, texts[path], adr_ids, policy)
        if globs.match(path, JOURNAL_GLOB):
            findings += _check_journal(path, texts[path], policy)
    return findings


def _check_journal(path: str, text: str, policy: Policy) -> list[Finding]:
    """Запись журнала: имя ГГГГ-ММ-ДД[-тема].md, дата в имени совпадает с датой в шапке.

    Одна запись на файл: общий файл дня создавал бы конфликты слияния у параллельных авторов.
    """
    name = PurePosixPath(path).name
    match = _JOURNAL_NAME.match(name)
    if not match:
        return [Finding(policy.docs_severity, "journal-name", path, "имя записи журнала: ГГГГ-ММ-ДД.md или ГГГГ-ММ-ДД-тема.md")]
    header, _ = frontmatter.parse(text)
    if header and header.get("date") and str(header["date"]) != match.group(1):
        return [Finding(policy.docs_severity, "journal-date", path, f"дата в шапке '{header['date']}' не совпадает с датой в имени файла ({match.group(1)})")]
    return []


def _check_adr(path: str, text: str, seen: dict[str, str], policy: Policy) -> list[Finding]:
    name = PurePosixPath(path).name
    match = _ADR_NAME.match(name)
    if not match:
        return [Finding(policy.docs_severity, "adr-name", path, "имя файла решения должно начинаться с номера NNNN-")]
    number = match.group(1)
    findings = []
    if number in seen:
        findings.append(Finding(policy.docs_severity, "adr-duplicate", path, f"номер {number} уже занят: {seen[number]}"))
    seen[number] = path
    header, _ = frontmatter.parse(text)
    if header and header.get("id") and header["id"] != f"ADR-{number}":
        findings.append(
            Finding(policy.docs_severity, "adr-id", path, f"id '{header['id']}' не совпадает с номером файла (ожидается ADR-{number})")
        )
    return findings


def _strip_code(text: str) -> list[tuple[int, str]]:
    """Строки без блоков кода и без встроенного кода, с номерами строк."""
    result = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if not in_fence:
            result.append((number, _INLINE_CODE.sub("", line)))
    return result


def check_links(root: Path, texts: dict[str, str], policy: Policy) -> list[Finding]:
    findings: list[Finding] = []
    root = root.resolve()
    for path in sorted(texts):
        base = (root / path).parent
        for number, line in _strip_code(texts[path]):
            for target in _LINK.findall(line):
                if target.startswith("#") or _SCHEME.match(target):
                    continue
                relative = unquote(target.split("#", 1)[0].split("?", 1)[0])
                if not relative:
                    continue
                resolved = (root / relative.lstrip("/")) if relative.startswith("/") else (base / relative)
                if not resolved.resolve().exists():
                    findings.append(
                        Finding(policy.docs_severity, "broken-link", f"{path}:{number}", f"ссылка ведёт в несуществующий путь: {target}")
                    )
    return findings
