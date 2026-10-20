"""Спецификации фич (docs/features/<slug>/spec.md) и раскладка каталогов репозитория.

Фича моделируется человеком вместе с ИИ и становится входом для разработки, когда её статус
`ready`. Машина проверяет то, что можно проверить: форму документа, отсутствие открытых вопросов,
ссылки на общую архитектуру, описанные словами скриншоты. Смысл проверяет независимый ИИ-ревьюер.

Шапка спецификации:

    ---
    type: feature
    status: draft | ready | dropped
    owner: логин GitHub
    touches: screen:S-cabinet, state:submitted     (необязательно, через запятую)
    ---
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .. import frontmatter, globs
from ..findings import WARN, Finding
from ..policy import Policy

REQUIRED_SECTIONS = ("Цель", "Требования", "Критерии приёмки", "Открытые вопросы")
_HEADING = re.compile(r"^(#{2,4})\s+(.+?)\s*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_OPEN_QUESTION = re.compile(r"^\s*[-*+]\s+\[ \]\s+\S")
_TOUCH = re.compile(r"^(?P<kind>[a-z]+):(?P<id>[A-Za-z0-9][\w.-]*)$")
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


@dataclass
class Feature:
    slug: str
    path: str
    status: str = ""
    owner: str = ""
    touches: list[str] = field(default_factory=list)
    open_questions: int = 0


def _sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        heading = _HEADING.match(line)
        if heading:
            current = heading.group(2).strip().rstrip(":").lower()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def _strip_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()


def parse(path: str, text: str) -> Feature:
    slug = PurePosixPath(path).parent.name
    header, body = frontmatter.parse(text)
    header = header or {}
    touches = [item.strip() for item in (header.get("touches") or "").split(",") if item.strip()]
    questions = _sections(body).get("открытые вопросы", "")
    return Feature(
        slug=slug,
        path=path,
        status=header.get("status", ""),
        owner=header.get("owner", ""),
        touches=touches,
        open_questions=sum(1 for line in questions.splitlines() if _OPEN_QUESTION.match(line)),
    )


def check(root: Path, paths: list[str], texts: dict[str, str], policy: Policy) -> list[Finding]:
    severity = policy.features_severity
    findings: list[Finding] = []
    specs = sorted(p for p in paths if globs.match(p, policy.features_spec_glob))
    architecture = "\n".join(
        texts.get(p) or _read(root, p) for p in paths if globs.match(p, policy.features_architecture_glob)
    )
    features: list[Feature] = []

    for path in specs:
        text = texts.get(path) or _read(root, path)
        header, body = frontmatter.parse(text)
        feature = parse(path, text)
        features.append(feature)
        if not policy.features_slug_pattern.match(feature.slug):
            findings.append(Finding(severity, "feature-slug", path, f"имя каталога фичи '{feature.slug}': строчные латинские буквы, цифры и дефис"))
        if header is None or header.get("type") != "feature":
            findings.append(Finding(severity, "feature-header", path, "нет шапки с type: feature"))
            continue
        if feature.status not in policy.features_statuses:
            findings.append(Finding(severity, "feature-header", path, f"status должен быть одним из: {', '.join(policy.features_statuses)}"))
        if not feature.owner:
            findings.append(Finding(severity, "feature-header", path, "в шапке нет owner (логин GitHub автора фичи)"))

        sections = _sections(body)
        missing = [name for name in REQUIRED_SECTIONS if name.lower() not in sections]
        if missing:
            findings.append(Finding(severity, "feature-section", path, f"нет разделов: {', '.join(missing)}"))

        ready = feature.status == "ready"
        if ready:
            findings += _ready_problems(path, sections, feature, policy)
        findings += _touch_problems(path, feature, architecture, policy, ready)

    findings += _image_problems(root, paths, texts, policy)
    findings += _overlaps(features)
    return findings


def _ready_problems(path: str, sections: dict[str, str], feature: Feature, policy: Policy) -> list[Finding]:
    severity = policy.features_severity
    problems = []
    if not _strip_comments(sections.get("цель", "")):
        problems.append("раздел «Цель» пуст")
    if not policy.trace_id_pattern.search(sections.get("требования", "")):
        problems.append("в разделе «Требования» нет ни одного REQ-...: функциональность без требования не разрабатывается")
    if not any(_LIST_ITEM.match(line) for line in sections.get("критерии приёмки", "").splitlines()):
        problems.append("«Критерии приёмки» должны быть списком проверяемых пунктов")
    if feature.open_questions:
        problems.append(f"открытых вопросов: {feature.open_questions}; готовая фича их не имеет")
    return [Finding(severity, "feature-not-ready", path, f"status: ready, но {problem}") for problem in problems]


def _touch_problems(path: str, feature: Feature, architecture: str, policy: Policy, ready: bool) -> list[Finding]:
    findings = []
    for item in feature.touches:
        match = _TOUCH.match(item)
        if not match or match.group("kind") not in policy.features_touch_kinds:
            findings.append(Finding(policy.features_severity, "feature-touches", path, f"'{item}': ожидается вид:ИД, вид из {', '.join(policy.features_touch_kinds)}"))
            continue
        if not re.search(rf"(?<![\w.-]){re.escape(match.group('id'))}(?![\w-])", architecture):
            severity = policy.features_severity if ready else WARN
            findings.append(Finding(severity, "feature-touches", path, f"'{item}' не описан в docs/architecture: сначала опишите его в общей архитектуре"))
    return findings


def _image_problems(root: Path, paths: list[str], texts: dict[str, str], policy: Policy) -> list[Finding]:
    findings = []
    for path in paths:
        pure = PurePosixPath(path)
        if not globs.match(path, policy.features_files_glob) or pure.suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        feature_dir = _feature_dir(pure)
        if feature_dir is None:
            continue
        referenced = any(
            pure.name in (texts.get(other) or _read(root, other))
            for other in paths
            if other.endswith(".md") and PurePosixPath(other).is_relative_to(feature_dir)
        )
        if not referenced:
            findings.append(Finding(policy.features_severity, "feature-image", path, "картинка не упомянута в документах фичи: опишите словами, что на ней (design.md или spec.md)"))
        size = (root / path).stat().st_size if (root / path).exists() else 0
        if size > policy.features_max_image_kb * 1024:
            findings.append(Finding(WARN, "feature-image-size", path, f"{size // 1024} КБ больше {policy.features_max_image_kb} КБ: уменьшите или обрежьте"))
    return findings


def _feature_dir(path: PurePosixPath) -> PurePosixPath | None:
    parts = path.parts
    if len(parts) < 4 or parts[:2] != ("docs", "features"):
        return None
    return PurePosixPath(*parts[:3])


def _overlaps(features: list[Feature]) -> list[Finding]:
    """Две живые фичи, заявившие один элемент архитектуры: их нужно согласовать до разработки."""
    owners: dict[str, list[Feature]] = {}
    for feature in features:
        if feature.status in ("draft", "ready"):
            for item in set(feature.touches):
                owners.setdefault(item, []).append(feature)
    findings = []
    for item, group in sorted(owners.items()):
        if len(group) > 1:
            names = ", ".join(f.slug for f in group)
            findings.append(Finding(WARN, "feature-overlap", group[-1].path, f"'{item}' затрагивают фичи: {names}; проверьте, что они не противоречат"))
    return findings


def check_layout(paths: list[str], policy: Policy) -> list[Finding]:
    """Каталоги в корне и разделы docs/: новые появляются только записанным решением.

    Файлы в корне не проверяются: их немного, они видны в каждом PR, а запрет мешал бы мелочам.
    """
    findings = []
    seen: set[str] = set()
    for path in paths:
        parts = PurePosixPath(path).parts
        root = parts[0]
        if len(parts) > 1 and root not in policy.layout_allowed_roots and root not in seen:
            seen.add(root)
            findings.append(Finding(policy.layout_severity, "layout-root", path, f"'{root}' нет среди разрешённых корней ([layout] в policy.toml): новый корень вводится решением"))
        if root == "docs" and len(parts) > 2 and parts[1] not in policy.layout_allowed_docs_dirs and f"docs/{parts[1]}" not in seen:
            seen.add(f"docs/{parts[1]}")
            findings.append(Finding(policy.layout_severity, "layout-docs", path, f"раздела docs/{parts[1]} нет среди разрешённых ([layout] в policy.toml)"))
    return findings


def _read(root: Path, path: str) -> str:
    try:
        return (root / path).read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, IsADirectoryError):
        return ""
