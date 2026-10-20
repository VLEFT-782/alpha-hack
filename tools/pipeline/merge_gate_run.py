"""Запуск ворот слияния: сбор фактов из GitHub, решение, слияние.

Вызывается workflow merge-gate. Код исполняется из main, не из PR.
Если решение «нельзя», это не ошибка запуска: код выхода 0, причины в сводке.
"""
from __future__ import annotations

import argparse
import os
import sys
import urllib.parse
from pathlib import Path

from . import gitutil
from . import policy as policy_module
from .checks import requirements
from .ghapi import Api, ApiError
from .merge_gate import Decision, decide, extract_closing_issue_numbers, extract_issue_numbers
from . import risk
from .risk import overall  # noqa: F401  (экспорт для удобства тестов)


def _out(message: str) -> None:
    print(message, file=sys.stderr)


def _write_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def gather_and_decide(api: Api, number: int, root: Path, pol: policy_module.Policy) -> tuple[dict, Decision]:
    pr = api.get(f"/pulls/{number}")
    head_sha = pr["head"]["sha"]
    reviews = api.paginate(f"/pulls/{number}/reviews")
    changed = api.paginate(f"/pulls/{number}/files")
    files: list[str] = []
    for item in changed:  # у переименования учитываем и старый путь: нельзя вынести файл из закрытой зоны тайком
        files.append(item["filename"])
        if item.get("previous_filename"):
            files.append(item["previous_filename"])
    check_runs = api.paginate(f"/commits/{head_sha}/check-runs", key="check_runs")

    issues: dict[int, str | None] = {}
    for issue_number in extract_issue_numbers(pr.get("body")):
        try:
            issue = api.get(f"/issues/{issue_number}")
        except ApiError as exc:
            if exc.status != 404:
                raise
            issues[issue_number] = None
            continue
        issues[issue_number] = None if issue.get("pull_request") else (issue.get("body") or "")

    known_ids = requirements.registry_ids(root, gitutil.worktree_files(root), pol)
    actor = None
    if pol.merge_maintainers and risk.overall(files, pol) == "high":
        actor = label_actor(api, number, pol.merge_label)
    decision = decide(
        pr=pr, reviews=reviews, check_runs=check_runs, files=files, issues=issues, known_ids=known_ids, policy=pol,
        label_actor=actor,
    )
    return pr, decision


def label_actor(api: Api, number: int, label: str) -> str | None:
    """Логин того, кто последним поставил метку слияния. None, если определить не удалось.

    После нового коммита метка снимается (reset_label), поэтому последняя постановка относится к
    текущей версии PR.
    """
    events = api.paginate(f"/issues/{number}/events")
    actor: str | None = None
    for event in sorted(events, key=lambda e: (e.get("created_at") or "", e.get("id", 0))):
        if event.get("event") == "labeled" and (event.get("label") or {}).get("name") == label:
            actor = (event.get("actor") or {}).get("login")
    return actor


def reset_label(api: Api, number: int, pol: policy_module.Policy) -> bool:
    """Снять метку слияния после нового коммита в PR. Возвращает True, если метка была снята.

    Метка означает решение человека «эта версия готова». Новый коммит это другая версия, которую
    человек ещё не видел, поэтому метка снимается, и её нужно поставить заново. Без этого правка,
    добавленная после метки (в том числе агентом), слилась бы без нового решения.
    """
    pr = api.get(f"/pulls/{number}")
    if pol.merge_label not in {label.get("name") for label in pr.get("labels") or []}:
        return False
    try:
        api.request("DELETE", f"/issues/{number}/labels/{urllib.parse.quote(pol.merge_label, safe='')}")
    except ApiError as exc:
        if exc.status != 404:  # метку уже сняли, это не ошибка
            raise
        return False
    try:
        api.request(
            "POST",
            f"/issues/{number}/comments",
            {"body": f"В PR появились новые коммиты, поэтому метка «{pol.merge_label}» снята. Проверьте изменения и поставьте метку снова."},
        )
    except ApiError as exc:
        _out(f"предупреждение: не удалось оставить комментарий о снятой метке: {exc}")
    return True


def close_linked_issues(api: Api, pr: dict) -> list[int]:
    """Закрыть задачи, на которые PR ссылается словами Closes/Fixes/Resolves. Возвращает закрытые номера.

    Встроенное закрытие GitHub на слияние ботом не сработало (задачи оставались открытыми), поэтому закрываем сами.
    Ошибки не фатальны: PR уже слит, а закрыть задачу можно вручную.
    """
    closed: list[int] = []
    for number in extract_closing_issue_numbers(pr.get("body")):
        try:
            issue = api.get(f"/issues/{number}")
            if issue.get("pull_request") or issue.get("state") != "open":
                continue
            api.request("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})
            closed.append(number)
        except ApiError as exc:
            _out(f"предупреждение: не удалось закрыть задачу #{number}: {exc}")
    return closed


def merge(api: Api, number: int, pr: dict, pol: policy_module.Policy) -> None:
    api.request(
        "PUT",
        f"/pulls/{number}/merge",
        {
            "merge_method": pol.merge_method,
            "sha": pr["head"]["sha"],  # если за это время в PR появились новые коммиты, GitHub откажет
            "commit_title": f"{pr['title']} (#{number})",
        },
    )
    # События, созданные токеном workflow, не запускают другие workflow, поэтому CI на main запускаем явно.
    try:
        api.request("POST", "/actions/workflows/ci.yml/dispatches", {"ref": pol.guard_default_branch})
    except ApiError as exc:
        _out(f"предупреждение: не удалось запустить CI на {pol.guard_default_branch}: {exc}")
    closed = close_linked_issues(api, pr)
    if closed:
        _out("закрыты задачи: " + ", ".join(f"#{n}" for n in closed))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/merge-gate", description=__doc__.split("\n\n")[0])
    parser.add_argument("--pr", type=int, required=True, help="номер PR")
    parser.add_argument("--dry-run", action="store_true", help="только решение, без слияния")
    parser.add_argument("--reset-label", action="store_true", help="в PR новые коммиты: снять метку слияния и ничего не сливать")
    args = parser.parse_args(argv)

    try:
        pol = policy_module.load()
        root = gitutil.toplevel(Path.cwd())
        api = Api(os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", ""))
        if args.reset_label:
            removed = reset_label(api, args.pr, pol)
            note = "метка слияния снята: в PR новые коммиты" if removed else "метки слияния не было, ничего не снимали"
            _out(note)
            _write_summary(f"### Ворота слияния для PR #{args.pr}\n\n{note}.")
            return 0
        pr, decision = gather_and_decide(api, args.pr, root, pol)
        text = f"### Ворота слияния для PR #{args.pr}\n\n{decision.summary()}"
        _out(decision.summary())
        _write_summary(text)
        if decision.allowed and not args.dry_run:
            merge(api, args.pr, pr, pol)
            _out(f"PR #{args.pr} слит ({pol.merge_method})")
            _write_summary(f"PR #{args.pr} слит ({pol.merge_method}).")
        return 0
    except (policy_module.PolicyError, gitutil.GitError, ApiError) as exc:
        _out(f"ОШИБКА: {exc}")
        return 2
