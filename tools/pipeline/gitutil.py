"""Тонкая обёртка над git. Команды без shell, аргументы списком."""
from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    """git вернул ошибку."""


def _git(args: list[str], cwd: Path) -> bytes:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git {' '.join(args)}: {detail}")
    return proc.stdout


def _split_z(raw: bytes) -> list[str]:
    return [p.decode("utf-8", errors="surrogateescape") for p in raw.split(b"\0") if p]


def toplevel(cwd: Path) -> Path:
    return Path(_git(["rev-parse", "--show-toplevel"], cwd).decode().strip())


def staged_files(root: Path) -> list[str]:
    """Добавленные, изменённые и переименованные файлы в индексе."""
    return _split_z(_git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], root))


def worktree_files(root: Path) -> list[str]:
    """Отслеживаемые и новые неигнорируемые файлы, существующие на диске."""
    raw = _git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], root)
    return [p for p in _split_z(raw) if (root / p).is_file() and not (root / p).is_symlink()]


def read_staged(root: Path, path: str, cap: int) -> tuple[int, bytes]:
    """Размер и содержимое файла из индекса. Содержимое пусто, если файл больше cap."""
    size = int(_git(["cat-file", "-s", f":{path}"], root).decode().strip())
    if size > cap:
        return size, b""
    return size, _git(["show", f":{path}"], root)


def read_worktree(root: Path, path: str, cap: int) -> tuple[int, bytes]:
    target = root / path
    size = target.stat().st_size
    if size > cap:
        return size, b""
    return size, target.read_bytes()


def commit_messages(root: Path, rev_args: list[str]) -> list[tuple[str, str]]:
    """Пары (sha, полное сообщение) для коммитов, выбранных rev_args."""
    raw = _git(["log", "--format=%H%x1f%B%x1e", *rev_args], root).decode("utf-8", errors="replace")
    result = []
    for chunk in raw.split("\x1e"):
        chunk = chunk.lstrip("\n")
        if not chunk.strip():
            continue
        sha, _, body = chunk.partition("\x1f")
        result.append((sha.strip(), body))
    return result


def _diff_range(rev_range: str) -> str:
    """Для diff нужен общий предок: 'A..B' → 'A...B'.

    Двухточечная форма сравнивала бы вершины деревьев, и PR, отставший от main,
    получил бы чужие правки main как собственные нарушения.
    """
    if ".." in rev_range and "..." not in rev_range:
        return rev_range.replace("..", "...", 1)
    return rev_range


def diff_name_status(root: Path, rev_range: str) -> list[tuple[str, str]]:
    """Пары (статус, путь) изменений диапазона. Переименования считаются удалением и добавлением."""
    raw = _git(["diff", "--no-renames", "--name-status", "-z", _diff_range(rev_range)], root)
    parts = [p.decode("utf-8", errors="surrogateescape") for p in raw.split(b"\0") if p]
    return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


def removed_lines(root: Path, rev_range: str, path: str) -> list[str]:
    """Удалённые или изменённые строки файла в диапазоне (без префикса '-')."""
    raw = _git(["diff", "-U0", "--no-renames", _diff_range(rev_range), "--", path], root).decode("utf-8", errors="replace")
    return [line[1:] for line in raw.splitlines() if line.startswith("-") and not line.startswith("---")]


def rev_list(root: Path, rev_args: list[str]) -> list[str]:
    """Коммиты в хронологическом порядке (старые первыми)."""
    out = _git(["rev-list", "--reverse", *rev_args], root).decode().split()
    return out


def commit_parents(root: Path, sha: str) -> list[str]:
    return _git(["rev-list", "--parents", "-n", "1", sha], root).decode().split()[1:]


def object_exists(root: Path, sha: str) -> bool:
    try:
        _git(["cat-file", "-e", f"{sha}^{{commit}}"], root)
        return True
    except GitError:
        return False


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    proc = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=root, capture_output=True)
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    raise GitError(proc.stderr.decode("utf-8", errors="replace").strip())


def commit_message(root: Path, sha: str) -> str:
    return _git(["log", "-1", "--format=%B", sha], root).decode("utf-8", errors="replace")


def run(root: Path, args: list[str]) -> str:
    """Выполнить произвольную git-команду и вернуть stdout (для охраны main и релиза)."""
    return _git(args, root).decode("utf-8", errors="replace")


def current_branch(root: Path) -> str:
    """Имя ветки. Работает и в репозитории без коммитов. 'HEAD' при detached HEAD."""
    try:
        return _git(["symbolic-ref", "--short", "HEAD"], root).decode().strip()
    except GitError:
        return "HEAD"
