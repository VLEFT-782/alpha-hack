"""Командная строка: tools/check <команда>.

Один и тот же код вызывают git-хуки, локальный запуск, хуки ИИ-агентов и CI.

Коды выхода: 0 — успех (возможны предупреждения), 1 — есть ошибки проверок,
2 — неверное использование или сломанная политика, 3 — неподдерживаемая среда.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import gitutil, globs
from . import policy as policy_module
from .checks import append_only, attribution, branch, commit_format, features, files, requirements, secrets
from .checks import docs as docs_checks
from .findings import ERROR, WARN, Finding, count

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2


def _out(message: str) -> None:
    print(message, file=sys.stderr)


def _report(findings: list[Finding], what: str) -> int:
    for finding in findings:
        _out(finding.format())
    errors, warnings = count(findings, ERROR), count(findings, WARN)
    if errors:
        _out(f"check {what}: НЕ ПРОЙДЕНО ({errors} ошибок, {warnings} предупреждений)")
        return EXIT_FAIL
    note = f" ({warnings} предупреждений)" if warnings else ""
    _out(f"check {what}: ok{note}")
    return EXIT_OK


def _read_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace")


def _scan_files(root: Path, pol: policy_module.Policy, staged: bool) -> list[Finding]:
    paths = gitutil.staged_files(root) if staged else gitutil.worktree_files(root)
    reader = gitutil.read_staged if staged else gitutil.read_worktree
    findings: list[Finding] = []
    for path in paths:
        size, data = reader(root, path, pol.secrets_max_scan)
        findings += files.check_file(path, size, pol)
        if data:
            findings += secrets.scan(data, path, pol)
    return findings


def _rev_args(rev_range: str) -> list[str]:
    """Для диапазона вида 000..SHA (первый пуш ветки) проверяем всю историю до SHA."""
    base, sep, head = rev_range.partition("..")
    if sep and base and set(base) == {"0"}:
        return [head]
    return [rev_range]


def _docs_findings(root: Path, pol: policy_module.Policy, strict: bool = False) -> tuple[list[Finding], requirements.Summary]:
    paths = gitutil.worktree_files(root)
    texts = {
        path: Path(root / path).read_text(encoding="utf-8", errors="replace")
        for path in paths
        if globs.match_any(path, pol.docs_markdown_globs)
    }
    findings = docs_checks.check_front_matter(texts, pol) + docs_checks.check_links(root, texts, pol)
    if pol.layout_allowed_roots:
        findings += features.check_layout(paths, pol)
    findings += features.check(root, paths, texts, pol)
    req_findings, summary = requirements.check(root, paths, pol, strict=strict)
    return findings + req_findings, summary


def _cmd_fast(args, pol, root):
    return _report(_scan_files(root, pol, staged=True), "fast")


def _cmd_full(args, pol, root):
    doc_findings, summary = _docs_findings(root, pol, strict=args.release)
    _out(f"требования: {summary.format()}")
    return _report(_scan_files(root, pol, staged=False) + doc_findings, "full")


def _cmd_docs(args, pol, root):
    doc_findings, summary = _docs_findings(root, pol)
    _out(f"требования: {summary.format()}")
    return _report(doc_findings, "docs")


def _cmd_append_only(args, pol, root):
    return _report(append_only.check_range(root, args.range, pol), "append-only")


def _cmd_commit_msg(args, pol, root):
    text = _read_text(args.file)
    findings = attribution.check_text(text, "commit-msg", pol)
    findings += commit_format.check_message(text, "commit-msg", pol)
    return _report(findings, "commit-msg")


def _cmd_commits(args, pol, root):
    findings: list[Finding] = []
    for sha, message in gitutil.commit_messages(root, _rev_args(args.range)):
        location = sha[:8]
        findings += attribution.check_text(message, location, pol)
        findings += commit_format.check_message(message, location, pol)
    return _report(findings, "commits")


def _cmd_branch(args, pol, root):
    name = args.name if args.name is not None else gitutil.current_branch(root)
    return _report(branch.check_name(name, pol), "branch")


def _cmd_text(args, pol, root):
    location = args.location or Path(args.file).name
    return _report(attribution.check_text(_read_text(args.file), location, pol), "text")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tools/check", description=__doc__.split("\n\n")[0])
    parser.add_argument("--policy", help="путь к policy.toml (по умолчанию из корня репозитория)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("fast", help="проверить файлы в индексе (для pre-commit)").set_defaults(func=_cmd_fast)
    p = sub.add_parser("full", help="проверить всю рабочую копию: файлы, секреты, документацию, требования (для CI)")
    p.add_argument("--release", action="store_true", help="строго: утверждённое обязательное требование без теста — ошибка")
    p.set_defaults(func=_cmd_full)
    sub.add_parser("docs", help="только документация и трассировка требований").set_defaults(func=_cmd_docs)

    p = sub.add_parser("append-only", help="проверить, что журналы и решения в диапазоне только дополняются")
    p.add_argument("range")
    p.set_defaults(func=_cmd_append_only)

    p = sub.add_parser("commit-msg", help="проверить файл с сообщением коммита (для commit-msg)")
    p.add_argument("file")
    p.set_defaults(func=_cmd_commit_msg)

    p = sub.add_parser("commits", help="проверить сообщения коммитов диапазона, например BASE..HEAD")
    p.add_argument("range")
    p.set_defaults(func=_cmd_commits)

    p = sub.add_parser("branch", help="проверить имя ветки (по умолчанию текущей)")
    p.add_argument("name", nargs="?")
    p.set_defaults(func=_cmd_branch)

    p = sub.add_parser("text", help="проверить текст (заголовок и описание PR) на подписи ИИ")
    p.add_argument("file")
    p.add_argument("--location", help="как называть источник в сообщениях")
    p.set_defaults(func=_cmd_text)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        pol = policy_module.load(args.policy)
        root = gitutil.toplevel(Path.cwd())
        return args.func(args, pol, root)
    except policy_module.PolicyError as exc:
        _out(f"ОШИБКА ПОЛИТИКИ: {exc}")
        return EXIT_USAGE
    except gitutil.GitError as exc:
        _out(f"ОШИБКА GIT: {exc}")
        return EXIT_USAGE
    except OSError as exc:
        _out(f"ОШИБКА ФАЙЛА: {exc}")
        return EXIT_USAGE
