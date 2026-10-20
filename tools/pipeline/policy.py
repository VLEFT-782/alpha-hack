"""Загрузка и строгая проверка policy.toml.

Сломанная политика должна падать громко: молча проверять по битым правилам хуже,
чем не проверять вовсе.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .findings import SEVERITIES

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "policy.toml"

TIERS = ("low", "medium", "high")


class PolicyError(Exception):
    """policy.toml некорректен."""


@dataclass(frozen=True)
class SecretRule:
    name: str
    severity: str
    regex: re.Pattern[str]
    allow_placeholders: bool


@dataclass(frozen=True)
class RiskRule:
    tier: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class FrontMatterRule:
    glob: str
    required: tuple[str, ...]


@dataclass(frozen=True)
class Policy:
    # подписи ИИ
    attribution_severity: str
    attribution_patterns: tuple[re.Pattern[str], ...]
    # коммиты и ветки
    commit_severity: str
    commit_subject: re.Pattern[str]
    commit_max_subject: int
    commit_skip_prefixes: tuple[str, ...]
    branch_severity: str
    branch_pattern: re.Pattern[str]
    # файлы и секреты
    files_severity: str
    files_forbidden: tuple[str, ...]
    files_allowed: tuple[str, ...]
    files_max_bytes: int
    secrets_max_scan: int
    secrets_waiver: str
    secrets_markers: tuple[str, ...]
    secrets_rules: tuple[SecretRule, ...]
    # уровни риска
    risk_default: str
    risk_rules: tuple[RiskRule, ...]
    # слияние
    merge_method: str
    merge_label: str
    merge_required_checks: tuple[str, ...]
    merge_maintainers: tuple[str, ...]
    merge_issue_tiers: tuple[str, ...]
    merge_approvals: dict[str, int]
    # журналы только дополняются
    append_only_severity: str
    append_only_paths: tuple[str, ...]
    append_only_allowed_removed: tuple[re.Pattern[str], ...]
    # документация
    docs_severity: str
    docs_markdown_globs: tuple[str, ...]
    docs_front_matter: tuple[FrontMatterRule, ...]
    # трассировка
    trace_severity: str
    trace_requirements_glob: str
    trace_id_pattern: re.Pattern[str]
    trace_test_globs: tuple[str, ...]
    trace_test_skip_globs: tuple[str, ...]
    trace_reference_globs: tuple[str, ...]
    trace_reference_skip_globs: tuple[str, ...]
    trace_test_required_groups: tuple[str, ...]
    trace_missing_test_severity: str
    # охрана main
    guard_default_branch: str
    guard_break_glass: str
    guard_snapshot_prefix: str
    guard_mode: str
    # релиз
    release_tag_prefix: str
    release_require_clean_room: bool
    # хуки агентов
    agent_unlock_env: str
    agent_audit_log: str
    # раскладка каталогов (необязательный раздел [layout])
    layout_severity: str = "error"
    layout_allowed_roots: tuple[str, ...] = ()
    layout_allowed_docs_dirs: tuple[str, ...] = ()
    # спецификации фич (необязательный раздел [features])
    features_severity: str = "error"
    features_spec_glob: str = "docs/features/*/spec.md"
    features_files_glob: str = "docs/features/**"
    features_architecture_glob: str = "docs/architecture/*.md"
    features_statuses: tuple[str, ...] = ("draft", "ready", "dropped")
    features_touch_kinds: tuple[str, ...] = ("screen", "state", "entity", "api", "event")
    features_slug_pattern: re.Pattern[str] = re.compile(r"^[a-z0-9][a-z0-9-]*$")
    features_max_image_kb: int = 1024


def _section(data: dict, name: str) -> dict:
    section = data.get(name)
    if not isinstance(section, dict):
        raise PolicyError(f"в policy.toml нет раздела [{name}]")
    return section


def _need(section: dict, key: str, types: tuple[type, ...], where: str):
    if key not in section:
        raise PolicyError(f"[{where}]: нет поля '{key}'")
    value = section[key]
    if isinstance(value, bool) and bool not in types:
        raise PolicyError(f"[{where}]: поле '{key}' имеет неверный тип")
    if not isinstance(value, types):
        raise PolicyError(f"[{where}]: поле '{key}' имеет неверный тип")
    return value


def _severity(section: dict, where: str) -> str:
    value = _need(section, "severity", (str,), where)
    if value not in SEVERITIES:
        raise PolicyError(f"[{where}]: severity должно быть одним из {SEVERITIES}, получено '{value}'")
    return value


def _choice(section: dict, key: str, allowed: tuple[str, ...], where: str) -> str:
    value = _need(section, key, (str,), where)
    if value not in allowed:
        raise PolicyError(f"[{where}]: '{key}' должно быть одним из {allowed}, получено '{value}'")
    return value


def _tier(value: object, where: str) -> str:
    if value not in TIERS:
        raise PolicyError(f"[{where}]: уровень риска должен быть одним из {TIERS}, получено '{value}'")
    return value  # type: ignore[return-value]


def _regex(pattern: object, where: str) -> re.Pattern[str]:
    if not isinstance(pattern, str):
        raise PolicyError(f"[{where}]: регулярное выражение должно быть строкой")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise PolicyError(f"[{where}]: некорректное регулярное выражение: {exc}") from exc


def _strings(section: dict, key: str, where: str) -> tuple[str, ...]:
    values = _need(section, key, (list,), where)
    if not all(isinstance(v, str) for v in values):
        raise PolicyError(f"[{where}]: '{key}' должно быть списком строк")
    return tuple(values)


def _table_list(section: dict, key: str, where: str, allow_empty: bool = False) -> list[dict]:
    raw = section.get(key)
    if not isinstance(raw, list) or (not raw and not allow_empty):
        raise PolicyError(f"[{where}]: нужен хотя бы один [[{where}.{key}]]")
    if not all(isinstance(item, dict) for item in raw):
        raise PolicyError(f"[{where}]: '{key}' должно быть списком таблиц")
    return raw


def from_dict(data: dict) -> Policy:
    attribution = _section(data, "attribution")
    commit = _section(data, "commit_message")
    branch = _section(data, "branch")
    files = _section(data, "files")
    secrets = _section(data, "secrets")
    risk = _section(data, "risk")
    merge = _section(data, "merge")
    append_only = _section(data, "append_only")
    docs = _section(data, "docs")
    trace = _section(data, "traceability")
    guard = _section(data, "guard")
    release = _section(data, "release")
    agent = _section(data, "agent")

    attribution_patterns = tuple(
        _regex(p, "attribution") for p in _strings(attribution, "patterns", "attribution")
    )
    if not attribution_patterns:
        raise PolicyError("[attribution]: список patterns не должен быть пустым")

    secret_rules = []
    for index, raw in enumerate(_table_list(secrets, "rules", "secrets")):
        where = f"secrets.rules[{index}]"
        allow = raw.get("allow_placeholders", False)
        if not isinstance(allow, bool):
            raise PolicyError(f"[{where}]: allow_placeholders должно быть true/false")
        secret_rules.append(
            SecretRule(
                name=_need(raw, "name", (str,), where),
                severity=_severity(raw, where),
                regex=_regex(raw.get("pattern"), where),
                allow_placeholders=allow,
            )
        )

    risk_rules = []
    for index, raw in enumerate(_table_list(risk, "rules", "risk")):
        where = f"risk.rules[{index}]"
        risk_rules.append(RiskRule(_tier(raw.get("tier"), where), _strings(raw, "paths", where)))

    approvals_raw = _need(merge, "approvals", (dict,), "merge")
    approvals = {}
    for tier in TIERS:
        value = _need(approvals_raw, tier, (int,), "merge.approvals")
        if value < 0:
            raise PolicyError(f"[merge.approvals]: {tier} не может быть отрицательным")
        approvals[tier] = value
    issue_tiers = _strings(merge, "issue_required_tiers", "merge")
    for tier in issue_tiers:
        _tier(tier, "merge.issue_required_tiers")

    front_matter = tuple(
        FrontMatterRule(
            _need(raw, "glob", (str,), f"docs.front_matter[{i}]"),
            _strings(raw, "required", f"docs.front_matter[{i}]"),
        )
        for i, raw in enumerate(_table_list(docs, "front_matter", "docs", allow_empty=True))
    )

    return Policy(
        attribution_severity=_severity(attribution, "attribution"),
        attribution_patterns=attribution_patterns,
        commit_severity=_severity(commit, "commit_message"),
        commit_subject=_regex(commit.get("subject_pattern"), "commit_message"),
        commit_max_subject=_need(commit, "subject_max_length", (int,), "commit_message"),
        commit_skip_prefixes=_strings(commit, "skip_prefixes", "commit_message"),
        branch_severity=_severity(branch, "branch"),
        branch_pattern=_regex(branch.get("pattern"), "branch"),
        files_severity=_severity(files, "files"),
        files_forbidden=_strings(files, "forbidden_names", "files"),
        files_allowed=_strings(files, "allowed_names", "files"),
        files_max_bytes=int(_need(files, "max_size_mb", (int, float), "files") * 1024 * 1024),
        secrets_max_scan=_need(secrets, "max_scan_bytes", (int,), "secrets"),
        secrets_waiver=_need(secrets, "waiver", (str,), "secrets"),
        secrets_markers=tuple(m.lower() for m in _strings(secrets, "placeholder_markers", "secrets")),
        secrets_rules=tuple(secret_rules),
        risk_default=_tier(risk.get("default"), "risk"),
        risk_rules=tuple(risk_rules),
        merge_method=_need(merge, "method", (str,), "merge"),
        merge_label=_need(merge, "label", (str,), "merge"),
        merge_required_checks=_strings(merge, "required_checks", "merge"),
        merge_maintainers=_strings(merge, "maintainers", "merge"),
        merge_issue_tiers=issue_tiers,
        merge_approvals=approvals,
        append_only_severity=_severity(append_only, "append_only"),
        append_only_paths=_strings(append_only, "paths", "append_only"),
        append_only_allowed_removed=tuple(
            _regex(p, "append_only") for p in _strings(append_only, "allowed_removed_lines", "append_only")
        ),
        docs_severity=_severity(docs, "docs"),
        docs_markdown_globs=_strings(docs, "markdown_globs", "docs"),
        docs_front_matter=front_matter,
        trace_severity=_severity(trace, "traceability"),
        trace_requirements_glob=_need(trace, "requirements_glob", (str,), "traceability"),
        trace_id_pattern=_regex(trace.get("id_pattern"), "traceability"),
        trace_test_globs=_strings(trace, "test_globs", "traceability"),
        trace_test_skip_globs=_strings(trace, "test_skip_globs", "traceability"),
        trace_reference_globs=_strings(trace, "reference_globs", "traceability"),
        trace_reference_skip_globs=_strings(trace, "reference_skip_globs", "traceability"),
        trace_test_required_groups=_strings(trace, "test_required_groups", "traceability"),
        trace_missing_test_severity=_choice(trace, "missing_test_severity", SEVERITIES, "traceability"),
        guard_default_branch=_need(guard, "default_branch", (str,), "guard"),
        guard_break_glass=_need(guard, "break_glass_trailer", (str,), "guard"),
        guard_snapshot_prefix=_need(guard, "snapshot_prefix", (str,), "guard"),
        guard_mode=_choice(guard, "mode", ("alert", "enforce"), "guard"),
        release_tag_prefix=_need(release, "tag_prefix", (str,), "release"),
        release_require_clean_room=_need(release, "require_clean_room", (bool,), "release"),
        agent_unlock_env=_need(agent, "unlock_env", (str,), "agent"),
        agent_audit_log=_need(agent, "audit_log", (str,), "agent"),
        **_layout_and_features(data),
    )


def _layout_and_features(data: dict) -> dict:
    """Разделы [layout] и [features] необязательны: без них проверки раскладки и фич выключены."""
    result: dict = {}
    layout = data.get("layout")
    if layout is not None:
        if not isinstance(layout, dict):
            raise PolicyError("[layout] должен быть таблицей")
        result.update(
            layout_severity=_severity(layout, "layout"),
            layout_allowed_roots=_strings(layout, "allowed_roots", "layout"),
            layout_allowed_docs_dirs=_strings(layout, "allowed_docs_dirs", "layout"),
        )
    features = data.get("features")
    if features is not None:
        if not isinstance(features, dict):
            raise PolicyError("[features] должен быть таблицей")
        max_kb = _need(features, "max_image_kb", (int,), "features")
        if max_kb <= 0:
            raise PolicyError("[features]: max_image_kb должно быть положительным")
        result.update(
            features_severity=_severity(features, "features"),
            features_spec_glob=_need(features, "spec_glob", (str,), "features"),
            features_files_glob=_need(features, "files_glob", (str,), "features"),
            features_architecture_glob=_need(features, "architecture_glob", (str,), "features"),
            features_statuses=_strings(features, "statuses", "features"),
            features_touch_kinds=_strings(features, "touch_kinds", "features"),
            features_slug_pattern=_regex(features.get("slug_pattern"), "features"),
            features_max_image_kb=max_kb,
        )
    return result


def load(path: Path | str | None = None) -> Policy:
    target = Path(path) if path else DEFAULT_PATH
    try:
        with target.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as exc:
        raise PolicyError(f"не найден файл политики: {target}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PolicyError(f"{target}: некорректный TOML: {exc}") from exc
    return from_dict(data)
