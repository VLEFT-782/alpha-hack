"""Релизный гейт: версия для жюри берётся только с проверенного коммита.

    tools/release-gate verify --name deadline   проверить, что main готов к релизу
    tools/release-gate tag    --name deadline   создать неизменяемый тег release/deadline

Тег ставится на тот коммит, где реально прошли все обязательные проверки, и не
передвигается: существующий тег перезаписать нельзя.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from . import gitutil
from . import policy as policy_module
from .ghapi import Api, ApiError
from .merge_gate import verify_checks

_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")


def _out(message: str) -> None:
    print(message, file=sys.stderr)


def tag_name(name: str, prefix: str) -> str:
    if not _NAME.match(name):
        raise ValueError("имя релиза: строчные буквы, цифры, '.', '_', '-', не длиннее 64 символов")
    return f"{prefix}{name}"


def clean_room_configured(root: Path) -> bool:
    return any((root / name).is_file() for name in COMPOSE_FILES) and (root / "tools" / "smoke").is_file()


def verify(api: Api, root: Path, pol: policy_module.Policy) -> list[str]:
    """Причины, по которым релиз невозможен. Пусто, если можно."""
    reasons: list[str] = []
    head = gitutil.run(root, ["rev-parse", "HEAD"]).strip()
    remote_head = api.get(f"/git/ref/heads/{pol.guard_default_branch}")["object"]["sha"]
    if head != remote_head:
        reasons.append(f"в {pol.guard_default_branch} появились новые коммиты ({remote_head[:8]}), релиз собирается с {head[:8]}")
    runs = api.paginate(f"/commits/{head}/check-runs", key="check_runs")
    reasons += verify_checks(runs, pol.merge_required_checks)
    if pol.release_require_clean_room and not clean_room_configured(root):
        reasons.append("не настроена проверка запуска «с нуля»: нужны compose.yaml и tools/smoke (шаг I4)")
    return reasons


def create_tag(root: Path, tag: str, sha: str) -> None:
    if gitutil.run(root, ["tag", "-l", tag]).strip() or gitutil.run(root, ["ls-remote", "--tags", "origin", f"refs/tags/{tag}"]).strip():
        raise ValueError(f"тег {tag} уже существует; релизные теги не перезаписываются")
    gitutil.run(root, ["-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                       "tag", "-a", tag, "-m", f"release {tag}", sha])
    gitutil.run(root, ["push", "origin", f"refs/tags/{tag}"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/release-gate", description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["verify", "tag"])
    parser.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    try:
        pol = policy_module.load()
        root = gitutil.toplevel(Path.cwd())
        tag = tag_name(args.name, pol.release_tag_prefix)
        if args.command == "verify":
            api = Api(os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", ""))
            reasons = verify(api, root, pol)
            for reason in reasons:
                _out(f"НЕЛЬЗЯ: {reason}")
            if reasons:
                return 1
            _out(f"релиз {tag} возможен")
            return 0
        sha = gitutil.run(root, ["rev-parse", "HEAD"]).strip()
        create_tag(root, tag, sha)
        _out(f"создан тег {tag} на {sha}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(f"### Релиз\n\nТег `{tag}`, коммит `{sha}`. Укажите их в README и в заявке жюри.\n")
        return 0
    except (policy_module.PolicyError, gitutil.GitError, ApiError, ValueError) as exc:
        _out(f"ОШИБКА: {exc}")
        return 2
