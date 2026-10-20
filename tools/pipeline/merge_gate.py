"""Ворота слияния: решают, можно ли слить PR в main.

Серверная защита main на нашем тарифе GitHub не работает, поэтому слияние делает
бот, а люди лишь ставят метку. Решение принимается чистой функцией decide():
она не ходит в сеть и полностью покрыта тестами.

Принципы (по опыту ревью Anthropic):
  * число одобрений зависит от уровня риска изменённых путей;
  * одобрение бота не считается одобрением человека;
  * одобрение действует только для конкретного коммита (head);
  * автор не одобряет собственный PR;
  * для высокого уровня риска метку слияния должен поставить мейнтейнер (если список задан): иначе
    любой участник с правом записи изменил бы правила и слил без чужого взгляда;
  * изменение требований к воротам само проходит ворота старой версии
    (workflow исполняет код из main, а не из PR).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import risk
from .checks import attribution
from .policy import Policy

_ISSUE_LINK = re.compile(r"(?i)\b(?:closes|fixes|resolves|refs|relates to)\s+#(\d+)")
# Закрываются только задачи с закрывающими словами; «Refs #N» лишь ссылка.
_CLOSING_LINK = re.compile(r"(?i)\b(?:closes|closed|fixes|fixed|resolves|resolved)\s+#(\d+)")
_HEADING = re.compile(r"^#{2,4}\s+(.+?)\s*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_PLACEHOLDERS = {"_no response_", "_нет ответа_", "n/a", "-", "tbd"}
# Техническая задача (пайплайн, инфраструктура, рефакторинг) не выводится из требования продукта.
# Это допустимо, но явно и с причиной: «нет: причина». Голое «нет» не принимается.
_NO_REQUIREMENT = re.compile(r"(?is)^\W*(?:нет|none)\b\s*[:—–-]\s*(?P<why>\S.*)$")
MIN_REASON_LENGTH = 15

REQUIRED_SECTIONS = ("Цель", "Критерии приёмки", "Требования")
_MEANINGFUL_REVIEW_STATES = {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}


@dataclass
class Decision:
    allowed: bool
    tier: str
    required_approvals: int
    approvals: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def summary(self) -> str:
        head = "МОЖНО СЛИВАТЬ" if self.allowed else "ПОКА НЕЛЬЗЯ"
        lines = [
            f"{head}: уровень риска {self.tier}, одобрений {len(self.approvals)} из {self.required_approvals}"
            + (f" ({', '.join(sorted(self.approvals))})" if self.approvals else "")
        ]
        lines += [f"- {reason}" for reason in self.reasons]
        return "\n".join(lines)


def extract_issue_numbers(body: str | None) -> list[int]:
    return sorted({int(n) for n in _ISSUE_LINK.findall(body or "")})


def extract_closing_issue_numbers(body: str | None) -> list[int]:
    return sorted({int(n) for n in _CLOSING_LINK.findall(body or "")})


def _sections(body: str) -> dict[str, str]:
    """Разделы задачи: заголовок уровня 2-4 и текст до следующего заголовка."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        heading = _HEADING.match(line)
        if heading:
            current = heading.group(1).strip().rstrip(":").lower()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def _meaningful(text: str) -> bool:
    cleaned = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    return bool(cleaned) and cleaned.lower() not in _PLACEHOLDERS


def spec_lint(body: str | None, known_ids: set[str], id_pattern: re.Pattern[str]) -> list[str]:
    """Причины, по которым описание задачи не считается спецификацией. Пусто, если всё в порядке."""
    reasons = []
    sections = _sections(body or "")
    for name in REQUIRED_SECTIONS:
        text = sections.get(name.lower(), "")
        if not _meaningful(text):
            reasons.append(f"в задаче нет заполненного раздела «{name}»")
    criteria = sections.get("критерии приёмки", "")
    if _meaningful(criteria) and not any(_LIST_ITEM.match(line) for line in criteria.splitlines()):
        reasons.append("«Критерии приёмки» должны быть списком проверяемых пунктов")
    requirements = sections.get("требования", "")
    if _meaningful(requirements):
        ids = {m.group(0) for m in id_pattern.finditer(requirements)}
        no_requirement = _NO_REQUIREMENT.match(requirements)
        if not ids and no_requirement and len(no_requirement.group("why").strip()) >= MIN_REASON_LENGTH:
            pass  # техническая задача с объяснённой причиной
        elif not ids:
            reasons.append(
                "в разделе «Требования» нет идентификаторов (REQ-...); для технической задачи напишите «нет: причина» (не короче "
                f"{MIN_REASON_LENGTH} символов)"
            )
        else:
            unknown = sorted(ids - known_ids)
            if unknown:
                reasons.append(f"неизвестные требования в задаче: {', '.join(unknown)}")
    return reasons


def verify_checks(check_runs: list[dict], required: tuple[str, ...]) -> list[str]:
    """Причины, по которым обязательные проверки не пройдены. Для каждого имени берётся последний запуск."""
    latest: dict[str, dict] = {}
    for run in check_runs:
        name = run.get("name", "")
        if name not in latest or run.get("id", 0) > latest[name].get("id", 0):
            latest[name] = run
    reasons = []
    for name in required:
        run = latest.get(name)
        if run is None:
            reasons.append(f"проверка «{name}» не запускалась для этого коммита")
        elif run.get("status") != "completed":
            reasons.append(f"проверка «{name}» ещё выполняется")
        elif run.get("conclusion") != "success":
            reasons.append(f"проверка «{name}» не пройдена ({run.get('conclusion')})")
    return reasons


def review_state(reviews: list[dict], head_sha: str, author: str) -> tuple[set[str], set[str]]:
    """(одобрившие текущий коммит, блокирующие). Учитывается последний значимый отзыв каждого человека."""
    latest: dict[str, dict] = {}
    for review in sorted(reviews, key=lambda r: (r.get("submitted_at") or "", r.get("id", 0))):
        user = review.get("user") or {}
        login = user.get("login")
        if not login or review.get("state") not in _MEANINGFUL_REVIEW_STATES:
            continue
        latest[login] = review
    approvers, blockers = set(), set()
    for login, review in latest.items():
        user = review.get("user") or {}
        if review["state"] == "CHANGES_REQUESTED":
            blockers.add(login)
        elif (
            review["state"] == "APPROVED"
            and review.get("commit_id") == head_sha
            and login != author
            and user.get("type") == "User"
        ):
            approvers.add(login)
    return approvers, blockers


def decide(
    *,
    pr: dict,
    reviews: list[dict],
    check_runs: list[dict],
    files: list[str],
    issues: dict[int, str | None],
    known_ids: set[str],
    policy: Policy,
    label_actor: str | None = None,
) -> Decision:
    tier = risk.overall(files, policy)
    required = policy.merge_approvals[tier]
    reasons: list[str] = []

    if pr.get("state") != "open":
        reasons.append("PR уже закрыт")
    if pr.get("draft"):
        reasons.append("PR в статусе черновика")
    if (pr.get("base") or {}).get("ref") != policy.guard_default_branch:
        reasons.append(f"целевая ветка должна быть {policy.guard_default_branch}")
    labels = {label.get("name") for label in pr.get("labels") or []}
    if policy.merge_label not in labels:
        reasons.append(f"нет метки «{policy.merge_label}»")

    reasons += verify_checks(check_runs, policy.merge_required_checks)

    for finding in attribution.check_text(pr.get("title") or "", "заголовок PR", policy):
        reasons.append(f"{finding.location}: подписи ИИ запрещены")

    head_sha = (pr.get("head") or {}).get("sha", "")
    author = (pr.get("user") or {}).get("login", "")
    approvers, blockers = review_state(reviews, head_sha, author)
    if blockers:
        reasons.append(f"есть запрос изменений от: {', '.join(sorted(blockers))}")
    if len(approvers) < required:
        reasons.append(
            f"нужно одобрений: {required} (от людей, не автора, на текущий коммит); есть: {len(approvers)}"
        )
    if tier == "high" and policy.merge_maintainers:
        maintainers = {login.lower() for login in policy.merge_maintainers}
        if label_actor is None:
            reasons.append("не удалось определить, кто поставил метку слияния: для высокого уровня риска это должен быть мейнтейнер")
        elif label_actor.lower() not in maintainers:
            reasons.append(
                f"для высокого уровня риска метку «{policy.merge_label}» должен поставить мейнтейнер "
                f"({', '.join(policy.merge_maintainers)}), а поставил {label_actor}"
            )

    if tier in policy.merge_issue_tiers:
        numbers = extract_issue_numbers(pr.get("body"))
        if not numbers:
            reasons.append("в описании PR нет ссылки на задачу (Closes #N или Refs #N)")
        else:
            problems: dict[int, list[str]] = {}
            for number in numbers:
                body = issues.get(number)
                problems[number] = (
                    ["задача не найдена"] if body is None else spec_lint(body, known_ids, policy.trace_id_pattern)
                )
            if all(problems.values()):
                for number, issue_reasons in problems.items():
                    reasons += [f"задача #{number}: {reason}" for reason in issue_reasons]

    return Decision(not reasons, tier, required, sorted(approvers), reasons)
