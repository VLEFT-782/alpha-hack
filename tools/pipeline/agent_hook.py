"""Хуки ИИ-агентов Claude Code.

Назначение: ловить случайные ошибки агента сразу, пока они не стали коммитом, и
возвращать агенту понятную обратную связь. Это НЕ граница безопасности: разбор
команд Bash эвристический и обходится (например, через интерпретатор). Авторитетный
барьер — CI, ворота слияния и охрана main.

События (настройка в .claude/settings.json):
  pre-bash       запрещает опасные git-команды, подписи ИИ, curl | sh и т.п.
  pre-edit       запрещает правку закрытых путей, секреты и файлы ключей в содержимом
  pre-mcp        пишущие вызовы GitHub MCP: только задачи по форме, PR и комментарии; без меток слияния
  post-edit      после правки проверяет файл и возвращает ошибки агенту
  stop           не даёт закончить работу, пока проверки репозитория красные (один раз)
  session-start  напоминает правила и состояние окружения

Аварийные переменные окружения (задаёт человек при запуске сессии, агент не может):
  PIPELINE_UNLOCK=1          разрешить правку закрытых путей и разрушительные git-операции
  PIPELINE_HOOKS_DISABLED=1  полностью отключить хуки (на случай поломки самих хуков)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import gitutil, globs, risk
from . import policy as policy_module
from . import merge_gate
from .checks import attribution, files as files_checks, requirements as requirements_checks, secrets as secrets_checks

DISABLED_ENV = "PIPELINE_HOOKS_DISABLED"

_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
_INTERPRETERS = _SHELLS | {"python", "python3", "node", "perl", "ruby"}
_WRAPPERS = {"env", "command", "builtin", "time", "nohup", "nice", "stdbuf", "sudo", "doas"}
_CRITICAL_RM_TARGETS = {"/", "/*", "~", "~/", "$HOME", "${HOME}", ".", "./", "..", "../", ".git", "./.git", "*", "./*"}
_COMMIT_VALUE_OPTIONS = {"-m", "-F", "-C", "-c", "-t", "--message", "--file", "--author", "--date", "--template",
                         "--reuse-message", "--reedit-message", "--fixup", "--squash", "--cleanup"}
_GIT_GLOBAL_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"}
_VALUE_LETTERS = set("mFCct")


@dataclass(frozen=True)
class Violation:
    rule: str
    message: str
    unlockable: bool = False


# --- разбор команды ---------------------------------------------------------

def split_commands(command: str) -> list[tuple[list[str], str]]:
    """Грубый разбор строки shell на команды. Возвращает пары (слова, разделитель после команды)."""
    result: list[tuple[list[str], str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_token = False
    quote: str | None = None
    i, n = 0, len(command)

    def end_token() -> None:
        nonlocal in_token
        if in_token:
            tokens.append("".join(buf))
            buf.clear()
            in_token = False

    def end_command(sep: str) -> None:
        end_token()
        if tokens:
            result.append((tokens.copy(), sep))
            tokens.clear()

    while i < n:
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                buf.append(c)
        elif quote == '"':
            if c == "\\" and i + 1 < n and command[i + 1] in '"\\$`\n':
                if command[i + 1] != "\n":
                    buf.append(command[i + 1])
                i += 1
            elif c == '"':
                quote = None
            else:
                buf.append(c)
        elif c == "\\" and i + 1 < n:
            if command[i + 1] != "\n":
                buf.append(command[i + 1])
                in_token = True
            i += 1
        elif c in "'\"":
            quote = c
            in_token = True
        elif c in " \t":
            end_token()
        elif c in "\n;":
            end_command(";")
        elif c == "&":
            if command[i : i + 2] == "&&":
                end_command("&&")
                i += 1
            else:
                end_command("&")
        elif c == "|":
            if command[i : i + 2] == "||":
                end_command("||")
                i += 1
            else:
                end_command("|")
        elif c == "#" and not in_token:
            while i < n and command[i] != "\n":
                i += 1
            continue
        else:
            buf.append(c)
            in_token = True
        i += 1
    end_command("")
    return result


_SUBSHELL = re.compile(r"\$\(|`|^\(")


def _expand_substitutions(commands: list[tuple[list[str], str]]) -> list[tuple[list[str], str]]:
    """Команды внутри $(...) и `...` становятся отдельными командами."""
    out: list[tuple[list[str], str]] = []
    for tokens, sep in commands:
        current: list[str] = []
        for token in tokens:
            parts = _SUBSHELL.split(token)
            if len(parts) == 1:
                current.append(token)
                continue
            if parts[0]:
                current.append(parts[0])
            for part in parts[1:]:
                if current:
                    out.append((current, ";"))
                current = [part] if part else []
        if current:
            out.append((current, sep))
    cleaned = []
    for tokens, sep in out:
        words = [word.rstrip(")`") for word in tokens]
        cleaned.append(([word for word in words if word], sep))
    return [(words, sep) for words, sep in cleaned if words]


def _strip_wrappers(tokens: list[str]) -> list[str]:
    tokens = list(tokens)
    while tokens:
        head = tokens[0]
        base = PurePosixPath(head).name
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", head):
            tokens.pop(0)
        elif base == "timeout":
            tokens.pop(0)
            while tokens and tokens[0].startswith("-"):
                tokens.pop(0)
            if tokens:
                tokens.pop(0)  # длительность
        elif base in _WRAPPERS:
            tokens.pop(0)
            while tokens and (tokens[0].startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])):
                tokens.pop(0)
        else:
            break
    return tokens


def _program(tokens: list[str]) -> str:
    return PurePosixPath(tokens[0]).name if tokens else ""


# --- правила для git --------------------------------------------------------

def _git_subcommand(args: list[str]) -> tuple[str, list[str], list[str]]:
    """(подкоманда, её аргументы, значения глобальных -c). Пропускает глобальные опции git."""
    config_values: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-c" and i + 1 < len(args):
            config_values.append(args[i + 1])
            i += 2
        elif arg in _GIT_GLOBAL_VALUE_OPTIONS:
            i += 2
        elif arg.startswith("-") and arg != "-":
            i += 1
        else:
            break
    if i >= len(args):
        return "", [], config_values
    return args[i], args[i + 1 :], config_values


def _check_git(args: list[str], branch: str, default_branch: str) -> Violation | None:
    sub, rest, config_values = _git_subcommand(args)
    for value in config_values:
        key, _, setting = value.partition("=")
        if key.lower() == "core.hookspath" and setting != ".githooks":
            return Violation("hooks-bypass", "нельзя подменять core.hooksPath: это отключает проверки")
    protected = {default_branch, "master"}

    if sub == "push":
        flags = [a for a in rest if a.startswith("-")]
        positional = [a for a in rest if not a.startswith("-")]
        refspecs = positional[1:]
        short_force = any(f.startswith("-") and not f.startswith("--") and "f" in f[1:] for f in flags)
        if "--force" in flags or short_force or any(r.startswith("+") for r in refspecs):
            return Violation("force-push", "force-push запрещён; на своей ветке используйте --force-with-lease")
        if "--no-verify" in flags:
            return Violation("no-verify", "--no-verify запрещён: он отключает проверки")
        if "--all" in flags or "--mirror" in flags:
            return Violation("push-main", "push --all и --mirror затрагивают main; пушьте конкретную ветку")
        for refspec in refspecs:
            destination = refspec.lstrip("+").split(":")[-1].removeprefix("refs/heads/")
            if destination in protected:
                return Violation("push-main", f"прямой пуш в {destination} запрещён: изменения идут через PR")
        if not refspecs and branch in protected:
            return Violation("push-main", f"вы на ветке {branch}: прямой пуш запрещён, работайте в ветке и открывайте PR")
    elif sub == "commit":
        skip_next = False
        for arg in rest:
            if skip_next:
                skip_next = False
                continue
            if arg == "--no-verify":
                return Violation("no-verify", "--no-verify запрещён: он отключает проверки")
            if arg in _COMMIT_VALUE_OPTIONS:
                skip_next = True
                continue
            if arg.startswith("-") and not arg.startswith("--"):
                for letter in arg[1:]:
                    if letter in _VALUE_LETTERS:
                        break
                    if letter == "n":
                        return Violation("no-verify", "git commit -n (--no-verify) запрещён: он отключает проверки")
    elif sub == "branch":
        flags = [a for a in rest if a.startswith("-")]
        if any(f in ("-d", "-D", "--delete") for f in flags) and any(a in protected for a in rest if not a.startswith("-")):
            return Violation("delete-main", "удалять main нельзя")
    elif sub == "reset" and "--hard" in rest:
        return Violation("destructive-git", "git reset --hard теряет несохранённую работу", unlockable=True)
    elif sub == "clean":
        forced = any(a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a[1:]) for a in rest)
        dry = any(a in ("-n", "--dry-run") for a in rest)
        if forced and not dry:
            return Violation("destructive-git", "git clean -f удаляет неотслеживаемые файлы безвозвратно", unlockable=True)
    elif sub in ("filter-branch", "filter-repo"):
        return Violation("destructive-git", f"git {sub} переписывает историю", unlockable=True)
    elif sub == "reflog" and any(a in ("expire", "delete") for a in rest):
        return Violation("destructive-git", "очистка reflog уничтожает возможность восстановления", unlockable=True)
    elif sub == "update-ref" and any(a == "-d" for a in rest):
        return Violation("destructive-git", "git update-ref -d удаляет ссылки", unlockable=True)
    elif sub == "gc" and any("prune=now" in a for a in rest):
        return Violation("destructive-git", "git gc --prune=now безвозвратно удаляет объекты", unlockable=True)
    elif sub == "config":
        if "core.hooksPath" in rest or "core.hookspath" in [a.lower() for a in rest]:
            index = [a.lower() for a in rest].index("core.hookspath")
            value = rest[index + 1] if index + 1 < len(rest) else ""
            if "--unset" in rest or "--unset-all" in rest or value != ".githooks":
                return Violation("hooks-bypass", "нельзя менять core.hooksPath: это отключает проверки")
    return None


def _shell_command_string(args: list[str]) -> str | None:
    """Строка команды для `sh -c '...'`, в том числе `bash -lc '...'` (-c внутри сгруппированных флагов)."""
    for position, arg in enumerate(args):
        if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
            return args[position + 1] if position + 1 < len(args) else None
    return None


def analyze_command(command: str, *, branch: str, policy: policy_module.Policy, unlocked: bool = False, _depth: int = 0) -> Violation | None:
    """Первое найденное нарушение или None. Эвристика, не граница безопасности."""
    if _depth > 3:
        return None
    default_branch = policy.guard_default_branch
    commands = _expand_substitutions(split_commands(command))
    programs = [_program(_strip_wrappers(tokens)) for tokens, _ in commands]

    for index, (raw_tokens, separator) in enumerate(commands):
        tokens = _strip_wrappers(raw_tokens)
        program = _program(tokens)
        args = tokens[1:]
        if not program:
            continue

        if program == "git":
            violation = _check_git(args, branch, default_branch)
            if violation and not (violation.unlockable and unlocked):
                return violation
            if _git_subcommand(args)[0] == "commit":
                for token in args:
                    if attribution.check_text(token, "commit", policy):
                        return Violation("attribution", "в сообщении коммита подписи и атрибуция ИИ запрещены")
        elif program == "gh" and args[:1] and args[0] in ("pr", "issue", "release"):
            if any(attribution.check_text(token, "gh", policy) for token in args):
                return Violation("attribution", "в описании PR и issue подписи и атрибуция ИИ запрещены")
        elif program == "rm":
            recursive = any(a in ("-r", "-R", "--recursive") or (a.startswith("-") and not a.startswith("--") and ("r" in a[1:] or "R" in a[1:])) for a in args)
            if recursive and any(a in _CRITICAL_RM_TARGETS for a in args if not a.startswith("-")):
                return Violation("destructive-rm", "рекурсивное удаление корня, домашнего каталога, .git или всего каталога запрещено")
        elif program in ("npm", "pnpm", "yarn") and args[:1] and args[0] in ("install", "i", "add") and any(a in ("-g", "--global") for a in args):
            return Violation("global-install", "глобальная установка пакетов запрещена: зависимости ставятся в проект и фиксируются в lock-файле")
        elif program in _SHELLS and _shell_command_string(args) is not None:
            nested = analyze_command(_shell_command_string(args), branch=branch, policy=policy, unlocked=unlocked, _depth=_depth + 1)
            if nested:
                return nested
        elif program == "eval" and args:
            nested = analyze_command(" ".join(args), branch=branch, policy=policy, unlocked=unlocked, _depth=_depth + 1)
            if nested:
                return nested

        if program in ("curl", "wget") and separator == "|" and index + 1 < len(programs) and programs[index + 1] in _INTERPRETERS:
            return Violation("pipe-to-shell", "запуск скачанного кода через конвейер (curl | sh) запрещён: сначала скачайте и прочитайте")
        if any(token.startswith(("<(curl", "<(wget")) for token in raw_tokens):
            return Violation("pipe-to-shell", "запуск скачанного кода запрещён: сначала скачайте и прочитайте")

    return attribution_in_text(command, commands, policy)


def attribution_in_text(command: str, commands: list[tuple[list[str], str]], policy: policy_module.Policy) -> Violation | None:
    """Подпись ИИ в тексте команды, создающей коммит или описание PR (в том числе внутри heredoc)."""
    creates_text = False
    for raw_tokens, _ in commands:
        tokens = _strip_wrappers(raw_tokens)
        program = _program(tokens)
        if program == "git" and _git_subcommand(tokens[1:])[0] == "commit":
            creates_text = True
        if program == "gh" and tokens[1:2] and tokens[1] in ("pr", "issue", "release"):
            creates_text = True
    if creates_text and attribution.check_text(command, "command", policy):
        return Violation("attribution", "в сообщении коммита или описании PR подписи и атрибуция ИИ запрещены")
    if creates_text and re.search(rf"(?i){re.escape(policy.guard_break_glass)}\s*:", command):
        return Violation(
            "break-glass",
            f"пометка «{policy.guard_break_glass}» отключает откат прямого коммита в main и предназначена для человека в аварии; агент её не ставит",
        )
    return None


# --- правила для правки файлов ---------------------------------------------

def _content_of(tool_name: str, tool_input: dict) -> str:
    parts = [tool_input.get("content"), tool_input.get("new_string"), tool_input.get("new_source")]
    for edit in tool_input.get("edits") or []:
        if isinstance(edit, dict):
            parts.append(edit.get("new_string"))
    return "\n".join(p for p in parts if isinstance(p, str))


def _only_status_changes(old: str, new: str) -> bool:
    old_lines, new_lines = old.splitlines(), new.splitlines()
    if len(old_lines) != len(new_lines):
        return False
    differing = [(a, b) for a, b in zip(old_lines, new_lines) if a != b]
    return bool(differing) and all(a.startswith("status:") and b.startswith("status:") for a, b in differing)


def _published(root: Path, relative: str, policy: policy_module.Policy, target: Path) -> bool:
    """Есть ли файл в основной ветке: только такие записи неприкосновенны.

    Черновик, которого в main ещё нет, автор правит свободно: опубликованную историю он не меняет,
    а CI всё равно сравнивает диапазон PR с main. Если основная ветка недоступна (нет ни origin/main,
    ни main), действует старое правило: существующий файл неприкосновенен.
    """
    branch = policy.guard_default_branch
    for ref in (f"origin/{branch}", branch):
        try:
            gitutil.run(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
        except gitutil.GitError:
            continue
        try:
            gitutil.run(root, ["cat-file", "-e", f"{ref}:{relative}"])
        except gitutil.GitError:
            return False
        return True
    return target.exists()


def analyze_edit(tool_name: str, tool_input: dict, *, root: Path, policy: policy_module.Policy, unlocked: bool) -> Violation | None:
    raw_path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(raw_path, str) or not raw_path:
        return None
    target = Path(raw_path)
    if not target.is_absolute():
        target = root / target
    try:
        relative = target.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None  # вне репозитория, не наша зона

    if relative == ".git" or relative.startswith(".git/"):
        return Violation("git-internals", "служебные файлы .git менять нельзя: хуки и конфигурация git неприкосновенны")

    for finding in files_checks.check_file(relative, 0, policy):
        if finding.severity == "error" and finding.rule == "forbidden-file":
            return Violation("forbidden-file", "файлы с секретами и ключами не создаются; для примера используйте .env.example")

    content = _content_of(tool_name, tool_input)
    if content and any(f.severity == "error" for f in secrets_checks.scan(content.encode(), relative, policy)):
        return Violation("secret-in-content", "в записываемом тексте найден секрет; уберите значение, используйте переменные окружения")

    if risk.tier_of(relative, policy) == "high" and not unlocked:
        return Violation(
            "locked-path",
            f"{relative} относится к закрытым путям (высокий риск). Правка только по решению человека: "
            f"запустите сессию с {policy.agent_unlock_env}=1 или внесите изменение вручную",
            unlockable=True,
        )

    if globs.match_any(relative, policy.append_only_paths) and target.exists() and not unlocked and _published(root, relative, policy, target):
        if tool_name == "Write":
            return Violation("append-only", f"{relative}: существующие записи не переписываются, добавляйте новые", unlockable=True)
        old, new = tool_input.get("old_string"), tool_input.get("new_string")
        if isinstance(old, str) and isinstance(new, str) and old not in new and not _only_status_changes(old, new):
            return Violation("append-only", f"{relative}: записи только дополняются (разрешены вставка и смена статуса)", unlockable=True)
    return None


# --- GitHub MCP: что агент может записывать ---------------------------------------

_GITHUB_PREFIX = "mcp__github__"
# Чтение: по именам инструментов сервера. Неизвестное имя считается записью и отклоняется.
_READ_PREFIXES = ("get_", "list_", "search_")
_READ_SUFFIXES = ("_read",)
_READ_NAMES = {"actions_get", "actions_list", "find_duplicate"}
# Единственные разрешённые записи, каждая со своей проверкой.
_ALLOWED_WRITES = ("issue_write", "create_pull_request", "add_issue_comment")


def _is_github_read(name: str) -> bool:
    return name.startswith(_READ_PREFIXES) or name.endswith(_READ_SUFFIXES) or name in _READ_NAMES


def _text_fields(tool_input: dict, *keys: str) -> str:
    return "\n".join(str(tool_input.get(key) or "") for key in keys)


def _mentions_exactly(value: object, needle: str) -> bool:
    """Есть ли среди значений (в списках и словарях тоже) строка, равная needle. Не зависит от имени параметра."""
    if isinstance(value, str):
        return value.strip().lower() == needle
    if isinstance(value, dict):
        return any(_mentions_exactly(item, needle) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_mentions_exactly(item, needle) for item in value)
    return False


def analyze_mcp(tool_name: str, tool_input: dict, *, policy: policy_module.Policy, root: Path) -> Violation | None:
    """Проверка вызовов GitHub MCP. Это страховка от ошибок агента, а не граница безопасности.

    Жёсткий барьер на слияние это токен без права записи в содержимое. Но слияние запускает метка,
    а метка ставится тем же инструментом, которым создаются задачи, поэтому её запрещаем здесь.
    """
    if not tool_name.startswith(_GITHUB_PREFIX):
        return None
    name = tool_name.removeprefix(_GITHUB_PREFIX)
    if _is_github_read(name):
        return None
    if name not in _ALLOWED_WRITES:
        return Violation(
            "github-write",
            f"{name}: агент не меняет GitHub этим инструментом. Разрешены: создание задачи по форме (issue_write, method=create), "
            "создание pull request и комментарий. Остальное делает человек.",
        )
    # Метка слияния запрещена в любом параметре любого разрешённого вызова: сервер может переименовать параметры.
    if _mentions_exactly(tool_input, policy.merge_label.lower()):
        return Violation(
            "github-merge-label",
            f"метка «{policy.merge_label}» запускает слияние и означает решение человека; агент её не ставит",
        )
    if attribution.check_text(_text_fields(tool_input, "title", "body"), "github", policy):
        return Violation("attribution", "в заголовке и тексте задач, PR и комментариев подписи и атрибуция ИИ запрещены")
    if name == "add_issue_comment":
        return None
    if name == "create_pull_request":
        if str(tool_input.get("head") or "") == policy.guard_default_branch:
            return Violation("github-pr", f"pull request нельзя создавать из ветки {policy.guard_default_branch}")
        return None
    # issue_write
    if str(tool_input.get("method") or "") != "create":
        return Violation(
            "github-issue-update",
            "агент создаёт задачи, но не правит существующие: метки, состояние и текст чужой задачи или PR меняет человек",
        )
    if not str(tool_input.get("title") or "").strip():
        return Violation("github-issue-spec", "у задачи нет заголовка")
    known = requirements_checks.registry_ids(root, gitutil.worktree_files(root), policy)
    reasons = merge_gate.spec_lint(str(tool_input.get("body") or ""), known, policy.trace_id_pattern)
    if reasons:
        return Violation(
            "github-issue-spec",
            "задача не по форме: " + "; ".join(reasons)
            + ". Нужны разделы «### Цель», «### Требования» (REQ-... или «нет: причина»), «### Критерии приёмки» списком.",
        )
    return None


# --- ввод-вывод ---------------------------------------------------------------

def _deny(message: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}}


def _root_for(payload: dict) -> Path:
    for candidate in (payload.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR"), os.getcwd()):
        if candidate:
            try:
                return gitutil.toplevel(Path(candidate))
            except (gitutil.GitError, OSError):
                continue
    return policy_module.ROOT


def audit(root: Path, policy: policy_module.Policy | None, event: str, **fields) -> None:
    """Журнал решений хуков. Содержимое команд и файлов не пишется. Ошибки журнала игнорируются."""
    try:
        relative = policy.agent_audit_log if policy else ".pipeline/audit.jsonl"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "event": event, **fields}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def handle(event: str, payload: dict, policy: policy_module.Policy, root: Path, env: dict[str, str] | None = None) -> tuple[int, dict | None, str]:
    """Обработать событие. Возвращает (код выхода, JSON для stdout, текст для stderr)."""
    env = os.environ if env is None else env
    unlocked = bool(env.get(policy.agent_unlock_env))
    session = payload.get("session_id", "")

    if event == "pre-bash":
        command = (payload.get("tool_input") or {}).get("command", "")
        try:
            branch = gitutil.current_branch(root)
        except gitutil.GitError:
            branch = ""
        violation = analyze_command(command, branch=branch, policy=policy, unlocked=unlocked)
        if violation:
            audit(root, policy, "pre-bash", decision="deny", rule=violation.rule, session=session)
            return 0, _deny(violation.message), ""
        return 0, None, ""

    if event == "pre-edit":
        violation = analyze_edit(payload.get("tool_name", ""), payload.get("tool_input") or {}, root=root, policy=policy, unlocked=unlocked)
        if violation:
            audit(root, policy, "pre-edit", decision="deny", rule=violation.rule, session=session)
            return 0, _deny(violation.message), ""
        return 0, None, ""

    if event == "pre-mcp":
        violation = analyze_mcp(payload.get("tool_name", ""), payload.get("tool_input") or {}, policy=policy, root=root)
        if violation:
            audit(root, policy, "pre-mcp", decision="deny", rule=violation.rule, session=session)
            return 0, _deny(violation.message), ""
        return 0, None, ""

    if event == "post-edit":
        tool_input = payload.get("tool_input") or {}
        raw_path = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not isinstance(raw_path, str):
            return 0, None, ""
        target = Path(raw_path) if Path(raw_path).is_absolute() else root / raw_path
        try:
            relative = target.resolve().relative_to(root.resolve()).as_posix()
            size, data = gitutil.read_worktree(root, relative, policy.secrets_max_scan)
        except (ValueError, OSError):
            return 0, None, ""
        findings = files_checks.check_file(relative, size, policy) + secrets_checks.scan(data, relative, policy)
        errors = [f for f in findings if f.severity == "error"]
        if errors:
            audit(root, policy, "post-edit", decision="feedback", rules=sorted({f.rule for f in errors}), session=session)
            return 2, None, "\n".join(f.format() for f in errors) + "\nИсправьте это до продолжения работы."
        return 0, None, ""

    if event == "stop":
        if payload.get("stop_hook_active"):
            return 0, None, ""  # уже продолжаем из-за этого хука: не зацикливаемся
        from . import cli  # локальный импорт: cli тяжелее остальных модулей

        findings = cli._scan_files(root, policy, staged=False)
        doc_findings, _ = cli._docs_findings(root, policy)
        errors = [f for f in findings + doc_findings if f.severity == "error"]
        if errors:
            audit(root, policy, "stop", decision="block", rules=sorted({f.rule for f in errors}), session=session)
            reason = "Проверки репозитория не пройдены, исправьте перед завершением:\n" + "\n".join(f.format() for f in errors[:20])
            return 0, {"decision": "block", "reason": reason}, ""
        return 0, None, ""

    if event == "session-start":
        return 0, {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": session_context(root, policy, unlocked)}}, ""

    if event == "prompt":
        card = mode_card(root)
        if card is None:
            return 0, None, ""
        return 0, {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": card}}, ""

    return 0, None, f"неизвестное событие хука: {event}"


def session_context(root: Path, policy: policy_module.Policy, unlocked: bool) -> str:
    try:
        branch = gitutil.current_branch(root)
    except gitutil.GitError:
        branch = "?"
    hooks_ok = False
    try:
        hooks_ok = gitutil.run(root, ["config", "--local", "--get", "core.hooksPath"]).strip() == ".githooks"
    except gitutil.GitError:
        pass
    closed = [path for rule in policy.risk_rules if rule.tier == "high" for path in rule.paths]
    lines = [
        f"Ветка: {branch}.",
        "Правила проекта: AGENTS.md. Нет спецификации — не пишите код, сообщите, чего не хватает.",
        "Подписи и атрибуция ИИ в коммитах и PR запрещены (хук отклонит).",
        "Закрытые пути (высокий уровень риска в policy.toml): " + ", ".join(closed) + ". Правит их только человек.",
        "Журналы docs/journal и docs/decisions только дополняются.",
        "Проверка репозитория: python3 tools/check full.",
    ]
    if not hooks_ok:
        lines.append("ВНИМАНИЕ: git-хуки не включены в этом клоне. Попросите человека выполнить tools/install-hooks.")
    if branch in (policy.guard_default_branch, "master"):
        lines.append(f"ВНИМАНИЕ: вы на {branch}. Прямые коммиты и пуши сюда запрещены: создайте ветку тип/описание.")
    if unlocked:
        lines.append(f"{policy.agent_unlock_env} включён человеком: закрытые пути разблокированы для этой сессии. Действуйте осторожно.")
    if os.environ.get(DISABLED_ENV):
        lines.append(f"ВНИМАНИЕ: {DISABLED_ENV} включён, хуки отключены.")
    lines.append(
        "НАЧАЛО СЕССИИ: до ответа на первое сообщение выполни протокол prompts/start.md "
        "(tools/status, задачи и PR из GitHub, меню действий для участника простыми словами)."
    )
    card = mode_card(root)
    if card:
        lines.append(card)
    return "\n".join(lines)


SESSION_FILE = ".pipeline/session.json"
_MODES = ("modeling", "building", "syncing")
_CARD_HEADING = "## Каждый ход"
_CARD_LIMIT = 1500


def mode_card(root: Path) -> str | None:
    """Напоминание текущего режима для каждого хода и после сжатия контекста.

    Режим записывает агент в .pipeline/session.json ({"mode": ..., "feature": ...}) при выборе действия.
    Текст карточки берётся из раздела «Каждый ход» файла prompts/<режим>.md: у промпта один источник.
    """
    try:
        data = json.loads((root / SESSION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    mode = data.get("mode") if isinstance(data, dict) else None
    if mode not in _MODES:
        return None
    try:
        text = (root / "prompts" / f"{mode}.md").read_text(encoding="utf-8")
    except OSError:
        return None
    _, _, rest = text.partition(_CARD_HEADING)
    card = rest.split("\n## ", 1)[0].strip()
    if not card:
        return None
    feature = data.get("feature") or "не выбрана"
    head = f"РЕЖИМ: {mode} (prompts/{mode}.md), фича: {feature}."
    return (head + "\n" + card)[:_CARD_LIMIT]


def main(argv: list[str] | None = None, stdin=None, stdout=None, stderr=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    if not argv:
        stderr.write("usage: tools/agent-hook <pre-bash|pre-edit|pre-mcp|post-edit|stop|session-start|prompt>\n")
        return 2
    event = argv[0]
    if os.environ.get(DISABLED_ENV):
        return 0
    try:
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        payload = {}
    root = _root_for(payload)
    policy = None
    try:
        policy = policy_module.load(root / "policy.toml" if (root / "policy.toml").is_file() else None)
        code, out, err = handle(event, payload, policy, root)
    except Exception as exc:  # noqa: BLE001 — хук не должен падать молча
        message = f"внутренняя ошибка хука {event}: {type(exc).__name__}: {exc}"
        audit(root, policy, event, decision="error", error=type(exc).__name__)
        if event in ("pre-bash", "pre-edit", "pre-mcp"):
            # закрыто по умолчанию: поломанный охранный хук не должен пропускать действие
            stdout.write(json.dumps(_deny(message + f". Для аварийной работы человек может задать {DISABLED_ENV}=1.")))
            return 0
        stderr.write(message + "\n")
        return 0
    if out is not None:
        stdout.write(json.dumps(out, ensure_ascii=False))
    if err:
        stderr.write(err + "\n")
    return code
