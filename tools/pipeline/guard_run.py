"""Запуск охраны main в workflow main-guard.

Код исполняется из ПРЕДЫДУЩЕЙ версии main, а не из только что запушенной:
иначе пуш, подменяющий саму охрану, судил бы себя сам.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import gitutil, guard
from . import policy as policy_module
from .ghapi import Api, ApiError


def _out(message: str) -> None:
    print(message, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/main-guard", description=__doc__.split("\n\n")[0])
    parser.add_argument("--event-file", default=os.environ.get("GITHUB_EVENT_PATH"), help="JSON события push")
    parser.add_argument("--apply", action="store_true", help="выполнять действия (без флага только решение)")
    args = parser.parse_args(argv)
    if not args.event_file:
        _out("ОШИБКА: не задан --event-file и нет GITHUB_EVENT_PATH")
        return 2
    try:
        pol = policy_module.load()
        root = gitutil.toplevel(Path.cwd())
        event = guard.load_event(args.event_file)
        token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
        api = Api(token, repo) if token and repo else None
        verdict, log = guard.run(root, event, pol, api, apply_changes=args.apply)
    except (policy_module.PolicyError, gitutil.GitError, ApiError, OSError, ValueError) as exc:
        _out(f"ОШИБКА: {exc}")
        return 2
    for line in log:
        _out(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("### main-guard\n\n" + "\n".join(f"- {line}" for line in log) + "\n")
    return 0
