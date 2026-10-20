"""Состояние рабочего места и проекта для начала сессии: tools/status.

Одна команда для любого ИИ-инструмента (Claude Code, Codex, OpenCode) и для человека. Говорит,
чего не хватает в окружении, что изменилось в main, какие фичи в работе и в каком режиме сессия.
Ничего не меняет, кроме `git fetch` (его можно выключить: --no-fetch). Данные GitHub (задачи, PR)
сюда не входят: их агент берёт через свой доступ к GitHub, если он есть.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import gitutil, globs
from . import policy as policy_module
from .checks import features as features_checks
from .checks import requirements as requirements_checks

MIN_PYTHON = (3, 11)
# Claude Code: с этой версии хук, который не запустился, блокирует действие (onFailure: block).
MIN_CLAUDE = (2, 1, 295)
SESSION_FILE = ".pipeline/session.json"


def _run(args: list[str], cwd: Path, timeout: int = 15) -> str | None:
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _version(text: str | None) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(part) for part in match.groups()) if match else None


def environment(root: Path) -> list[dict]:
    """Проверки окружения: name, ok, note. ok=None означает «не применимо»."""
    items = []
    py = sys.version_info[:2]
    items.append({"name": "python", "ok": py >= MIN_PYTHON, "note": f"{py[0]}.{py[1]}, нужно 3.11+"})
    hooks = _run(["git", "config", "--local", "--get", "core.hooksPath"], root)
    items.append({"name": "git-хуки", "ok": hooks == ".githooks", "note": "включены" if hooks == ".githooks" else "выполните tools/install-hooks"})
    if shutil.which("claude"):
        version = _version(_run(["claude", "--version"], root))
        ok = version is not None and version >= MIN_CLAUDE
        note = ".".join(map(str, version)) if version else "версия не определена"
        items.append({"name": "claude-code", "ok": ok, "note": note + ("" if ok else ", нужно 2.1.295+ (claude update): иначе защитные хуки при сбое молча пропускают действие")})
    else:
        items.append({"name": "claude-code", "ok": None, "note": "не установлен: защитных хуков нет, правила держит CI"})
    items.append({"name": "docker", "ok": shutil.which("docker") is not None, "note": "нужен для запуска решения целиком"})
    return items


def git_state(root: Path, branch: str, fetch: bool) -> dict:
    if fetch:
        _run(["git", "fetch", "--quiet", "origin"], root, timeout=30)
    current = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], root) or "?"
    dirty = _run(["git", "status", "--porcelain"], root)
    upstream = f"origin/{branch}"
    counts = _run(["git", "rev-list", "--left-right", "--count", f"HEAD...{upstream}"], root)
    ahead = behind = None
    if counts:
        ahead, behind = (int(n) for n in counts.split())
    recent = _run(["git", "log", upstream, "--since=36.hours", "--format=%h %an: %s"], root) or ""
    return {
        "branch": current,
        "uncommitted": len(dirty.splitlines()) if dirty else 0,
        "ahead_of_main": ahead,
        "behind_main": behind,
        "recent_main": recent.splitlines()[:15],
    }


def feature_table(root: Path, pol: policy_module.Policy) -> list[dict]:
    rows = []
    for path in sorted(p for p in gitutil.worktree_files(root) if globs.match(p, pol.features_spec_glob)):
        feature = features_checks.parse(path, (root / path).read_text(encoding="utf-8", errors="replace"))
        rows.append({"slug": feature.slug, "status": feature.status, "owner": feature.owner,
                     "open_questions": feature.open_questions, "touches": feature.touches, "path": path})
    return rows


def requirements_summary(root: Path, pol: policy_module.Policy) -> str:
    _, summary = requirements_checks.check(root, gitutil.worktree_files(root), pol)
    return summary.format()


def session(root: Path) -> dict | None:
    try:
        data = json.loads((root / SESSION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def collect(root: Path, pol: policy_module.Policy, fetch: bool = True) -> dict:
    return {
        "environment": environment(root),
        "git": git_state(root, pol.guard_default_branch, fetch),
        "features": feature_table(root, pol),
        "requirements": requirements_summary(root, pol),
        "session": session(root),
    }


def render(state: dict) -> str:
    lines = ["# Состояние", "", "## Окружение"]
    for item in state["environment"]:
        mark = {True: "ок", False: "НЕТ", None: "—"}[item["ok"]]
        lines.append(f"- {item['name']}: {mark} ({item['note']})")
    git = state["git"]
    lines += ["", "## Git", f"- ветка: {git['branch']}, незакоммиченных файлов: {git['uncommitted']}"]
    if git["behind_main"] is not None:
        lines.append(f"- относительно main: впереди на {git['ahead_of_main']}, отстаёт на {git['behind_main']}")
    lines.append("- новое в main за 36 часов:" + ("" if git["recent_main"] else " ничего"))
    lines += [f"  - {entry}" for entry in git["recent_main"]]
    lines += ["", "## Фичи (docs/features)"]
    if not state["features"]:
        lines.append("- пока нет ни одной")
    for row in state["features"]:
        questions = f", открытых вопросов: {row['open_questions']}" if row["open_questions"] else ""
        lines.append(f"- {row['slug']}: {row['status'] or '?'} (владелец {row['owner'] or '?'}{questions})")
    lines += ["", f"Требования: {state['requirements']}", "", "## Сессия"]
    current = state["session"]
    lines.append(f"- режим: {current.get('mode')}, фича: {current.get('feature') or '—'}" if current else "- режим не выбран")
    return "\n".join(lines)


def render_summary(state: dict) -> str:
    """Сводка проекта для страницы запуска CI (GITHUB_STEP_SUMMARY): только то, что считает машина."""
    lines = ["## Состояние проекта", "", f"**Требования:** {state['requirements']}", "", "### Фичи"]
    if not state["features"]:
        lines.append("Пока нет ни одной (`docs/features/`).")
    else:
        lines += ["", "| Фича | Статус | Владелец | Открытых вопросов |", "|---|---|---|---|"]
        for row in state["features"]:
            lines.append(f"| {row['slug']} | {row['status'] or '?'} | {row['owner'] or '?'} | {row['open_questions']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/status", description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="вывести JSON")
    parser.add_argument("--no-fetch", action="store_true", help="не обращаться к GitHub (git fetch)")
    parser.add_argument("--summary", action="store_true", help="Markdown-сводка проекта для страницы запуска CI (без окружения и ветки)")
    args = parser.parse_args(argv)
    try:
        pol = policy_module.load()
        root = gitutil.toplevel(Path.cwd())
    except (policy_module.PolicyError, gitutil.GitError) as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 2
    state = collect(root, pol, fetch=not args.no_fetch)
    if args.summary:
        print(render_summary(state))
    else:
        print(json.dumps(state, ensure_ascii=False, indent=2) if args.json else render(state))
    return 0
