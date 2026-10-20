"""Охрана main: обнаружение и исправление нарушений, раз серверный запрет недоступен.

Что считается нарушением:
  * перезапись истории (force-push): main возвращается на прежний коммит;
  * коммиты, попавшие в main в обход PR: откатываются обратными коммитами (история не теряется).

Что разрешено:
  * первый пуш в пустой main;
  * слияния PR (через бота или вручную: ворота слияния проверяют сам PR);
  * прямой коммит с пометкой «Break-Glass: причина». Он не откатывается, но заводит issue.

Если проверить факты не удалось (например, API недоступен), ничего не откатываем,
а поднимаем тревогу: ложный откат хуже, чем отложенное обнаружение.

Решение принимает чистая функция evaluate(). Исполнение отделено и тестируется
на настоящих git-репозиториях.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import gitutil
from .ghapi import Api, ApiError
from .policy import Policy

OK, BOOTSTRAP, REVERT, RESTORE, ALERT = "ok", "bootstrap", "revert", "restore", "alert"

_BOT_IDENTITY = ["-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]


@dataclass
class CommitFact:
    sha: str
    message: str
    merged_pr: bool


@dataclass
class Verdict:
    action: str
    reason: str
    commits: list[str] = field(default_factory=list)
    break_glass: list[tuple[str, str]] = field(default_factory=list)


def break_glass_reason(message: str, trailer: str) -> str | None:
    match = re.search(rf"(?im)^{re.escape(trailer)}:\s*(\S.*)$", message)
    return match.group(1).strip() if match else None


def evaluate(
    *,
    before: str,
    forced: bool,
    before_known: bool,
    descends: bool,
    commits: list[CommitFact],
    policy: Policy,
) -> Verdict:
    if before and set(before) == {"0"}:
        return Verdict(BOOTSTRAP, "первый пуш в main")
    if not before_known:
        return Verdict(
            ALERT,
            "прежний коммит main недоступен: возможна перезапись истории. Восстановите main из последнего снимка backup/main/*",
        )
    if forced or not descends:
        return Verdict(RESTORE, "история main переписана (force-push)")
    direct: list[str] = []
    glass: list[tuple[str, str]] = []
    for commit in commits:
        if commit.merged_pr:
            continue
        reason = break_glass_reason(commit.message, policy.guard_break_glass)
        if reason:
            glass.append((commit.sha, reason))
        else:
            direct.append(commit.sha)
    if direct:
        return Verdict(REVERT, "коммиты попали в main в обход PR и ворот слияния", direct, glass)
    note = " (есть аварийный обход)" if glass else ""
    return Verdict(OK, f"все коммиты пришли через слияние PR{note}", [], glass)


def merged_pr_lookup(
    api: Api, base: str, sleep: Callable[[float], None] = time.sleep, attempts: int = 3
) -> Callable[[str], bool]:
    """Привязан ли коммит к PR, слитому в ветку base.

    API привязки отстаёт от слияния, а форму сообщения (squash, merge, rebase) мы не контролируем,
    поэтому повторяем для любого непривязанного коммита: лишние секунды дешевле ложного отката.
    Учитываются только PR в base: PR в другую ветку не делает коммит законным для main.
    """

    def lookup(sha: str) -> bool:
        for attempt in range(attempts):
            pulls = api.get(f"/commits/{sha}/pulls")
            if any(pr.get("merged_at") and (pr.get("base") or {}).get("ref") == base for pr in pulls):
                return True
            if attempt < attempts - 1:
                sleep(5)
        return False

    return lookup


def collect(root: Path, event: dict, lookup: Callable[[str], bool], policy: Policy) -> tuple[Verdict, str, str]:
    before, after = event.get("before", ""), event.get("after", "")
    if before and set(before) == {"0"}:
        return evaluate(before=before, forced=False, before_known=True, descends=True, commits=[], policy=policy), before, after
    known = gitutil.object_exists(root, before)
    if not known:  # после force-push старый объект может быть доступен только на сервере
        try:
            gitutil.run(root, ["fetch", "--no-tags", "origin", before])
        except gitutil.GitError:
            pass
        known = gitutil.object_exists(root, before)
    descends = known and gitutil.is_ancestor(root, before, after)
    commits: list[CommitFact] = []
    if known and descends and not event.get("forced"):
        for sha in gitutil.rev_list(root, [f"{before}..{after}"]):
            message = gitutil.commit_message(root, sha)
            commits.append(CommitFact(sha, message, lookup(sha)))
    verdict = evaluate(
        before=before,
        forced=bool(event.get("forced")),
        before_known=known,
        descends=descends,
        commits=commits,
        policy=policy,
    )
    return verdict, before, after


def _issue(api: Api | None, title: str, body: str, log: list[str]) -> None:
    log.append(f"issue: {title}")
    if api is None:
        return
    try:
        api.request("POST", "/issues", {"title": title, "body": body})
    except ApiError as exc:
        log.append(f"не удалось завести issue: {exc}")


def snapshot(root: Path, sha: str, policy: Policy, push: bool, now: dt.datetime, log: list[str]) -> None:
    name = f"{policy.guard_snapshot_prefix}/{now:%Y%m%d-%H%M%S}-{sha[:7]}"
    if gitutil.run(root, ["tag", "-l", name]).strip():
        return
    gitutil.run(root, ["tag", name, sha])
    if push:
        gitutil.run(root, ["push", "origin", f"refs/tags/{name}"])
    log.append(f"снимок: {name}")


def _manual_fix(verdict: Verdict, before: str, after: str, who: str, branch: str, policy: Policy) -> str:
    """Текст issue для режима alert: что случилось и какой командой это исправить."""
    head = f"{verdict.reason}.\n\nПуш: {before[:8]}..{after[:8]} ({who}). Охрана работает в режиме «{policy.guard_mode}» ([guard].mode в policy.toml), поэтому {branch} не изменялся."
    if verdict.action == RESTORE:
        fix = (
            f"Вернуть {branch} на прежний коммит (испорченный сначала сохраните тегом):\n\n"
            f"```\ngit tag {policy.guard_snapshot_prefix}/pre-restore-{after[:7]} {after}\n"
            f"git push origin refs/tags/{policy.guard_snapshot_prefix}/pre-restore-{after[:7]}\n"
            f"git push --force-with-lease={branch}:{after} origin {before}:{branch}\n```"
        )
    else:
        shas = " ".join(reversed(verdict.commits))
        fix = f"Откатить коммиты обратными (или оформить их как PR):\n\n```\ngit revert --no-edit {shas}\n```"
    return f"{head}\n\n{fix}"


def apply(
    root: Path,
    verdict: Verdict,
    *,
    before: str,
    after: str,
    actor: str,
    policy: Policy,
    api: Api | None,
    push: bool = True,
    now: dt.datetime | None = None,
) -> list[str]:
    """Выполнить решение. Возвращает журнал действий."""
    log: list[str] = [f"{verdict.action}: {verdict.reason}"]
    now = now or dt.datetime.now(dt.timezone.utc)
    branch = policy.guard_default_branch
    who = f"@{actor}" if actor else "неизвестный автор"

    for sha, reason in verdict.break_glass:
        _issue(
            api,
            f"[main-guard] Аварийный обход в {branch}: {sha[:8]}",
            f"{who} добавил(а) коммит {sha} прямо в {branch} с пометкой {policy.guard_break_glass}.\n\nПричина: {reason}\n\nРазберите, нужно ли оформить это как обычное изменение.",
            log,
        )

    if verdict.action == BOOTSTRAP:
        # Снимок на каждое слияние давал бы сотни тегов. Регулярные снимки делает workflow snapshot раз в сутки,
        # а возврат после force-push опирается на прежний коммит из события, а не на снимок.
        snapshot(root, after, policy, push, now, log)
    elif verdict.action == ALERT:
        _issue(api, f"[main-guard] Требуется ручная проверка {branch}", f"{verdict.reason}\n\nПуш: {before}..{after} ({who}).", log)
    elif verdict.action in (RESTORE, REVERT) and policy.guard_mode != "enforce":
        _issue(api, f"[main-guard] Нарушение в {branch}: нужно исправить вручную", _manual_fix(verdict, before, after, who, branch, policy), log)
    elif verdict.action == RESTORE:
        pre_restore = f"{policy.guard_snapshot_prefix}/pre-restore-{now:%Y%m%d-%H%M%S}-{after[:7]}"
        gitutil.run(root, ["tag", pre_restore, after])
        if push:
            # Сначала сохраняем испорченный коммит на сервере: без этого он остался бы только на runner'е.
            gitutil.run(root, ["push", "origin", f"refs/tags/{pre_restore}"])
            gitutil.run(
                root,
                ["push", f"--force-with-lease=refs/heads/{branch}:{after}", "origin", f"{before}:refs/heads/{branch}"],
            )
        log.append(f"{branch} возвращён на {before[:8]}; испорченный коммит сохранён тегом pre-restore")
        _issue(api, f"[main-guard] Перезапись истории {branch} откатена", f"{who} переписал(а) историю {branch} ({before[:8]} → {after[:8]}). Состояние восстановлено автоматически.", log)
    elif verdict.action == REVERT:
        try:
            for sha in reversed(verdict.commits):
                args = list(_BOT_IDENTITY) + ["revert", "--no-edit"]
                if len(gitutil.commit_parents(root, sha)) > 1:
                    args += ["-m", "1"]
                gitutil.run(root, args + [sha])
        except gitutil.GitError as exc:
            try:
                gitutil.run(root, ["revert", "--abort"])
            except gitutil.GitError:
                pass
            log.append(f"автоматический откат не удался: {exc}")
            _issue(api, f"[main-guard] Прямые коммиты в {branch}: нужен ручной откат", f"{who}: {', '.join(c[:8] for c in verdict.commits)}. Автоматический откат не удался: {exc}", log)
            return log
        if push:
            gitutil.run(root, ["push", "origin", f"HEAD:refs/heads/{branch}"])
        log.append(f"откатаны коммиты: {', '.join(c[:8] for c in verdict.commits)}")
        _issue(
            api,
            f"[main-guard] Прямые коммиты в {branch} откатены",
            f"{who} добавил(а) в {branch} коммиты в обход PR: {', '.join(c[:8] for c in verdict.commits)}.\n\nОни откатаны обратными коммитами. Оформите изменение через PR. Если это была крайняя необходимость, добавьте в сообщение коммита «{policy.guard_break_glass}: причина».",
            log,
        )
    return log


def run(
    root: Path,
    event: dict,
    policy: Policy,
    api: Api | None,
    *,
    apply_changes: bool,
    sleep: Callable[[float], None] = time.sleep,
    now: dt.datetime | None = None,
) -> tuple[Verdict, list[str]]:
    ref = event.get("ref", "")
    if ref != f"refs/heads/{policy.guard_default_branch}":
        return Verdict(OK, f"пуш в {ref}, не в {policy.guard_default_branch}"), []
    actor = (event.get("pusher") or {}).get("name", "")
    before, after = event.get("before", ""), event.get("after", "")
    try:
        lookup = merged_pr_lookup(api, policy.guard_default_branch, sleep) if api is not None else (lambda sha: False)
        verdict, before, after = collect(root, event, lookup, policy)
    except (ApiError, gitutil.GitError) as exc:
        verdict = Verdict(ALERT, f"не удалось проверить пуш: {exc}")
    log = [f"{verdict.action}: {verdict.reason}"]
    if apply_changes:
        log = apply(root, verdict, before=before, after=after, actor=actor, policy=policy, api=api, now=now)
    return verdict, log


def load_event(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))
