"""Резервная копия и восстановление базы (docs/features/backup-restore/spec.md, REQ-QLT-022).

Команды `backup` и `restore` в `start.sh` и `deploy.sh` проверяются с заглушкой `docker` в PATH:
вызовы и их порядок, файлы, коды выхода. Настоящая база не нужна, сеть не используется.
Реальная проверка (копия, затем восстановление на настоящей базе) это ручной сценарий из
`docs/architecture/operations.md` и шаг в CI.

Контракт с исполнителем (что ожидают тесты):
- вызовы Docker идут как `docker compose ... exec -T db <команда>`; файл копии читается и пишется
  через стандартный ввод и вывод (`pg_dump -Fc > файл`, `pg_restore ... < файл`);
- база запущена: `docker compose ... ps --status running --services` печатает строку `db`;
- снятие: `exec -T db pg_dump -Fc ...`, затем проверка полным чтением
  `exec -T db pg_restore -f /dev/null` со вводом из файла (вызов `pg_restore --list` проверкой
  не считается, он может быть только дополнением);
- восстановление: та же проверка `pg_restore -f /dev/null`, `stop` с `server`,
  `DROP DATABASE ... WITH (FORCE)` и `CREATE DATABASE ... OWNER alpha` (текст SQL в аргументах
  или в стандартном вводе вызова `exec -T db`), `exec -T db pg_restore --no-owner ...` со
  вводом из файла, `up` с `server`,
  ожидание готовности запросом `curl` к адресу, содержащему `/ready`;
- путь по умолчанию `deploy/backups/alpha-ГГГГММДД-ЧЧММСС.dump` относительно каталога скриптов.

- `backup` печатает абсолютный путь и подсказку `restore` с ним; запрос подтверждения называет
  `backup` и говорит, что данные пропадут; сообщение о сбое загрузки говорит о другой копии и о
  частично загруженной базе; прерывание `backup` (SIGINT, SIGTERM) удаляет незаконченный файл;
  `--` отделяет путь, начинающийся с дефиса.

Заглушка (`docker`) управляется переменными окружения: FAKE_DB_RUNNING=0 (база не запущена),
FAKE_DUMP_EMPTY=1 (pg_dump ничего не печатает), FAKE_DUMP_SLEEP=1 (pg_dump печатает начало дампа
и засыпает на 30 секунд), FAKE_RESTORE_LIST_FAIL=1 (любая проверка `pg_restore` завершается
кодом 1), FAKE_TRUNCATED=1 (`pg_restore --list` проходит, а `pg_restore -f /dev/null` завершается
кодом 1, как у обрезанной копии), FAKE_RESTORE_FAIL=1 (загрузка `pg_restore` кодом 1).
"""

import hashlib
import itertools
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

import pytest
from test_deployment import EXECUTABLE, ROOT, Sandbox
from test_deployment import sandbox as base_sandbox  # noqa: F401 — фикстура, имя другое

from app.domain.base import value_object

SCRIPTS = ("start.sh", "deploy.sh")
USAGE_ERROR = 2
FAILURE = 1
DUMP = b"PGDMP\x00synthetic custom-format dump\r\n" + bytes(range(256))
DUMP_SHA = hashlib.sha256(DUMP).hexdigest()
NAME_PATTERN = r"alpha-\d{8}-\d{6}\.dump"
NAME_FORMAT = "alpha-%Y%m%d-%H%M%S.dump"
OWNER_ONLY = 0o600
BACKUPS = Path("deploy") / "backups"
CANCELLED = "Отменено"
NOT_RUNNING = "база не запущена"

FAKE_TOOL = """#!PYTHON
# Заглушка docker и curl: пишет вызов в журнал (по строке JSON), ведёт себя по переменным FAKE_*.
import hashlib
import json
import os
import sys
import time

DUMP = DUMP_BYTES
tool = os.path.basename(sys.argv[0])
args = sys.argv[1:]
data = b""
if tool == "docker" and "exec" in args and not sys.stdin.isatty():
    data = sys.stdin.buffer.read()
text = ""
if b"\\0" not in data and "pg_restore" not in args:
    text = data.decode("utf-8", errors="replace")
record = {
    "tool": tool,
    "args": args,
    "stdin_size": len(data),
    "stdin_sha": hashlib.sha256(data).hexdigest(),
    "stdin_text": text,
}
with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\\n")
if tool != "docker":
    sys.exit(0)
if "ps" in args and "--services" in args:
    if os.environ.get("FAKE_DB_RUNNING") != "0":
        print("db")
    sys.exit(0)
if "exec" in args and "pg_dump" in args:
    if os.environ.get("FAKE_DUMP_EMPTY") != "1":
        sys.stdout.buffer.write(DUMP)
        sys.stdout.buffer.flush()
    if os.environ.get("FAKE_DUMP_SLEEP") == "1":
        time.sleep(30)
    sys.exit(0)
if "exec" in args and "pg_restore" in args:
    if "--list" in args:
        broken = os.environ.get("FAKE_RESTORE_LIST_FAIL") == "1"
    elif "-f" in args:
        broken = "1" in (os.environ.get("FAKE_RESTORE_LIST_FAIL"), os.environ.get("FAKE_TRUNCATED"))
    else:
        broken = os.environ.get("FAKE_RESTORE_FAIL") == "1"
    sys.exit(1 if broken else 0)
sys.exit(0)
"""


def spellings(path: Path) -> tuple[str, ...]:
    """Как путь может быть напечатан: как есть или экранированным для оболочки; и с `resolve`."""
    return tuple(
        {text for item in (path, path.resolve()) for text in (str(item), shlex.quote(str(item)))}
    )


def mentions(output: str, path: Path) -> bool:
    return any(text in output for text in spellings(path))


def restore_hints(output: str) -> list[str]:
    return [line for line in output.splitlines() if "restore" in line]


@value_object
class Invocation:
    """Один вызов заглушки: кто вызван, аргументы и что пришло на стандартный ввод."""

    tool: str
    args: tuple[str, ...]
    stdin_sha: str
    stdin_text: str

    @property
    def is_docker(self) -> bool:
        return self.tool == "docker"

    @property
    def runs_in_db(self) -> bool:
        """`exec -T db ...`: команда внутри контейнера базы без терминала."""
        if not self.is_docker or "exec" not in self.args:
            return False
        tail = self.args[self.args.index("exec") + 1 :]
        return "-T" in tail and "db" in tail

    def runs(self, program: str) -> bool:
        if not self.runs_in_db:
            return False
        tail = self.args[self.args.index("db") + 1 :]
        return program in tail

    def sql(self) -> str:
        """Текст SQL вызова (аргументы и ввод), без различий регистра и пробелов."""
        if not self.runs_in_db or self.runs("pg_restore") or self.runs("pg_dump"):
            return ""
        return " ".join(f"{' '.join(self.args)} {self.stdin_text}".split()).upper()

    def comes_before(self, first: str, second: str) -> bool:
        return first in self.args and second in self.args[self.args.index(first) :]


def reads_fully(args: Sequence[str]) -> bool:
    return any(
        first == "-f" and second == "/dev/null" for first, second in itertools.pairwise(args)
    )


def checking(call: Invocation) -> bool:
    return call.runs("pg_restore") and reads_fully(call.args)


def dumping(call: Invocation) -> bool:
    return call.runs("pg_dump") and "-Fc" in call.args


def loading(call: Invocation) -> bool:
    return (
        call.runs("pg_restore")
        and "--list" not in call.args
        and not reads_fully(call.args)
        and "--no-owner" in call.args
    )


def stopping(call: Invocation) -> bool:
    return call.is_docker and call.comes_before("stop", "server")


def starting(call: Invocation) -> bool:
    return call.is_docker and call.comes_before("up", "server")


def dropping(call: Invocation) -> bool:
    sql = call.sql()
    return "DROP DATABASE" in sql and "WITH (FORCE)" in sql and "ALPHA" in sql


def creating(call: Invocation) -> bool:
    sql = call.sql()
    return "CREATE DATABASE" in sql and "OWNER ALPHA" in sql


def asking_state(call: Invocation) -> bool:
    return (
        call.is_docker
        and "ps" in call.args
        and "--services" in call.args
        and "running" in call.args
    )


def waiting_ready(call: Invocation) -> bool:
    return call.tool == "curl" and any("/ready" in argument for argument in call.args)


def any_up(call: Invocation) -> bool:
    return call.is_docker and "up" in call.args


DESTRUCTIVE: Sequence[Callable[[Invocation], bool]] = (
    stopping,
    dropping,
    creating,
    loading,
    any_up,
)


@value_object
class Outcome:
    code: int
    output: str
    calls: tuple[Invocation, ...]

    def index(self, matches: Callable[[Invocation], bool]) -> int:
        """Номер первого подходящего вызова; нет такого: тест падает с перечнем вызовов."""
        for number, call in enumerate(self.calls):
            if matches(call):
                return number
        listing = "\n".join(" ".join((c.tool, *c.args)) for c in self.calls) or "(нет вызовов)"
        raise AssertionError(f"нет ожидаемого вызова ({matches.__name__}); были:\n{listing}")

    def has(self, matches: Callable[[Invocation], bool]) -> bool:
        return any(matches(call) for call in self.calls)

    def touched_data(self) -> bool:
        return any(self.has(matches) for matches in DESTRUCTIVE)


def read_log(log: Path) -> tuple[Invocation, ...]:
    if not log.exists():
        return ()
    found = []
    for line in log.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        found.append(
            Invocation(
                tool=record["tool"],
                args=tuple(record["args"]),
                stdin_sha=record["stdin_sha"],
                stdin_text=record["stdin_text"],
            )
        )
    return tuple(found)


def run_script(
    box: Sandbox,
    script: str,
    *args: str,
    stdin: str = "",
    extra: Mapping[str, str] | None = None,
    umask: str = "022",
) -> Outcome:
    bash = shutil.which("bash")
    assert bash is not None
    done = subprocess.run(  # noqa: S603 — скрипты из репозитория, заглушка docker в PATH
        [bash, "-c", 'umask "$1"; shift; exec bash "$@"', "bash", umask, f"./{script}", *args],
        cwd=box.root,
        env=box.environment(extra or {}),
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    return Outcome(code=done.returncode, output=done.stdout + done.stderr, calls=read_log(box.log))


@pytest.fixture
def box(base_sandbox: Sandbox) -> Sandbox:  # noqa: F811
    """Песочница из test_deployment с заглушками, умеющими pg_dump и pg_restore."""
    shutil.rmtree(base_sandbox.root / BACKUPS, ignore_errors=True)
    script = FAKE_TOOL.replace("#!PYTHON", f"#!{sys.executable}").replace("DUMP_BYTES", repr(DUMP))
    for name in ("docker", "curl"):
        path = base_sandbox.bin_dir / name
        path.write_text(script, encoding="utf-8")
        path.chmod(EXECUTABLE)
    return base_sandbox


def backups(box: Sandbox) -> list[Path]:
    directory = box.root / BACKUPS
    return sorted(directory.iterdir()) if directory.is_dir() else []


def make_dump(box: Sandbox, name: str = "saved.dump") -> Path:
    path = box.root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(DUMP)
    return path


def assert_restored_in_order(result: Outcome, dump: Path) -> None:
    steps = (checking, stopping, dropping, creating, loading, starting)
    positions = [result.index(step) for step in steps]
    assert positions == sorted(set(positions)), f"неверный порядок шагов: {positions}"
    assert result.calls[positions[0]].stdin_sha == DUMP_SHA
    assert result.calls[positions[4]].stdin_sha == DUMP_SHA
    assert dump.read_bytes() == DUMP


# ---------------------------------------------------------------------------
# Снятие копии, успех
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_creates_a_named_nonempty_file_and_checks_it(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: файл по шаблону в deploy/backups, pg_dump -Fc в контейнере db, проверка, код 0
    result = run_script(box, script, "backup")
    assert result.code == 0, result.output
    (created,) = backups(box)
    assert created.parent == box.root / BACKUPS
    assert datetime.strptime(created.name, NAME_FORMAT)  # noqa: DTZ007 — разбор имени, не время
    assert created.read_bytes() == DUMP
    assert mentions(result.output, created)
    assert result.index(asking_state) < result.index(dumping) < result.index(checking)
    assert result.calls[result.index(checking)].stdin_sha == DUMP_SHA
    assert not result.touched_data()


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_tells_how_to_restore(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: подсказка, как восстановить, с абсолютным путём файла
    result = run_script(box, script, "backup")
    assert result.code == 0, result.output
    (created,) = backups(box)
    assert created.is_absolute()
    assert any(mentions(line, created) for line in restore_hints(result.output)), result.output


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_prints_the_absolute_path_for_a_relative_argument(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: путь и подсказка абсолютные, команда работает из любого каталога
    result = run_script(box, script, "backup", "relative copy.dump")
    assert result.code == 0, result.output
    target = box.root / "relative copy.dump"
    assert target.read_bytes() == DUMP
    assert mentions(result.output, target)
    assert any(mentions(line, target) for line in restore_hints(result.output)), result.output


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_to_a_given_path_writes_exactly_there(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: с аргументом файл создаётся по указанному пути, в deploy/backups ничего
    target = box.root / "elsewhere" / "my copy.dump"
    target.parent.mkdir()
    result = run_script(box, script, "backup", str(target))
    assert result.code == 0, result.output
    assert target.read_bytes() == DUMP
    assert backups(box) == []
    assert mentions(result.output, target)
    assert result.calls[result.index(checking)].stdin_sha == DUMP_SHA


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_creates_the_default_directory_itself(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: каталог создаётся сам
    assert not (box.root / BACKUPS).exists()
    result = run_script(box, script, "backup")
    assert result.code == 0, result.output
    assert (box.root / BACKUPS).is_dir()


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("umask", ["022", "000", "002"])
def test_backup_file_is_readable_by_the_owner_only(box: Sandbox, script: str, umask: str) -> None:
    # REQ-QLT-022: права 600 при любой маске создания файлов
    result = run_script(box, script, "backup", umask=umask)
    assert result.code == 0, result.output
    (created,) = backups(box)
    assert stat.S_IMODE(created.stat().st_mode) == OWNER_ONLY


def test_backup_file_with_a_given_path_is_owner_only_too(box: Sandbox) -> None:
    # REQ-QLT-022
    target = box.root / "named.dump"
    result = run_script(box, "start.sh", "backup", str(target), umask="000")
    assert result.code == 0, result.output
    assert stat.S_IMODE(target.stat().st_mode) == OWNER_ONLY


# ---------------------------------------------------------------------------
# Снятие копии, отказы
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_refuses_when_the_database_is_not_running(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: «база не запущена: ./start.sh», код 1, файл не создан, дамп не снимался
    result = run_script(box, script, "backup", extra={"FAKE_DB_RUNNING": "0"})
    assert result.code == FAILURE, result.output
    assert NOT_RUNNING in result.output
    assert "./start.sh" in result.output
    assert backups(box) == []
    assert result.has(asking_state)
    assert not result.has(dumping)


def test_backup_to_a_given_path_creates_nothing_when_the_database_is_not_running(
    box: Sandbox,
) -> None:
    # REQ-QLT-022
    target = box.root / "named.dump"
    result = run_script(box, "start.sh", "backup", str(target), extra={"FAKE_DB_RUNNING": "0"})
    assert result.code == FAILURE, result.output
    assert not target.exists()
    assert not result.has(dumping)


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_never_overwrites_an_existing_file(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: сообщение, код 1, содержимое не изменено, дамп не снимался
    target = box.root / "keep.dump"
    target.write_bytes(b"precious earlier copy")
    result = run_script(box, script, "backup", str(target))
    assert result.code == FAILURE, result.output
    assert "keep.dump" in result.output
    assert target.read_bytes() == b"precious earlier copy"
    assert not result.has(dumping)


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_removes_the_file_when_the_check_fails(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: проверка pg_restore --list не прошла: файл удалён, код 1
    result = run_script(box, script, "backup", extra={"FAKE_RESTORE_LIST_FAIL": "1"})
    assert result.code == FAILURE, result.output
    assert result.has(dumping)
    assert result.has(checking)
    assert backups(box) == []


def test_backup_removes_a_given_file_when_the_check_fails(box: Sandbox) -> None:
    # REQ-QLT-022
    target = box.root / "named.dump"
    result = run_script(
        box, "start.sh", "backup", str(target), extra={"FAKE_RESTORE_LIST_FAIL": "1"}
    )
    assert result.code == FAILURE, result.output
    assert not target.exists()


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_rejects_an_empty_dump_and_removes_it(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: файл должен быть не пуст, даже если pg_restore --list его принял
    result = run_script(box, script, "backup", extra={"FAKE_DUMP_EMPTY": "1"})
    assert result.code == FAILURE, result.output
    assert result.has(dumping)
    assert backups(box) == []


# ---------------------------------------------------------------------------
# Восстановление, разбор параметров до Docker
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("args", [(), ("--yes",)], ids=["bare", "only-yes"])
def test_restore_without_a_file_shows_usage_and_skips_docker(
    box: Sandbox, script: str, args: tuple[str, ...]
) -> None:
    # REQ-QLT-022: без файла справка и код 2, Docker не вызывается
    result = run_script(box, script, "restore", *args)
    assert result.code == USAGE_ERROR, result.output
    usage = [line for line in result.output.splitlines() if "restore" in line and "--yes" in line]
    assert usage, f"справка не описывает restore ... --yes:\n{result.output}"
    assert result.calls == ()


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_of_a_missing_file_fails_before_docker(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: файла нет: сообщение с путём и код 1, Docker не вызывается
    result = run_script(box, script, "restore", "no-such.dump", "--yes")
    assert result.code == FAILURE, result.output
    assert "no-such.dump" in result.output
    assert result.calls == ()


# ---------------------------------------------------------------------------
# Восстановление, проверка файла и подтверждение
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("answer", ["да\n", ""], ids=["yes-answer", "with-yes-flag"])
def test_restore_leaves_data_alone_when_the_file_fails_the_check(
    box: Sandbox, script: str, answer: str
) -> None:
    # REQ-QLT-022: не читается: сообщение с именем файла, код 1, без остановки и пересоздания базы
    dump = make_dump(box, "broken.dump")
    flags = () if answer else ("--yes",)
    result = run_script(
        box,
        script,
        "restore",
        str(dump),
        *flags,
        stdin=answer,
        extra={"FAKE_RESTORE_LIST_FAIL": "1"},
    )
    assert result.code == FAILURE, result.output
    assert "broken.dump" in result.output
    assert result.has(checking)
    assert not result.touched_data()
    assert dump.read_bytes() == DUMP


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize(
    "answer",
    ["нет\n", "\n", "", "yes\n", "y\n", "да, но потом\n", "нет\nда\n"],
    ids=["no", "blank-line", "end-of-input", "yes-in-english", "y", "extra-words", "second-line"],
)
def test_restore_is_cancelled_without_a_clear_yes(box: Sandbox, script: str, answer: str) -> None:
    # REQ-QLT-022: другой ответ или пустой ввод: «Отменено», код 1, база не тронута
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), stdin=answer)
    assert result.code == FAILURE, result.output
    assert CANCELLED in result.output
    assert not result.touched_data()
    assert dump.read_bytes() == DUMP


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("answer", ["нет\n", "да\n"], ids=["declined", "confirmed"])
def test_restore_prompt_warns_about_data_loss_and_names_backup(
    box: Sandbox, script: str, answer: str
) -> None:
    # REQ-QLT-022: запрос подтверждения: данные пропадут, свежую копию снимает backup
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), stdin=answer)
    lowered = result.output.lower()
    assert "backup" in lowered, result.output
    assert "пропад" in lowered, result.output


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_without_the_prompt_flag_stays_quiet_about_cancelling(
    box: Sandbox, script: str
) -> None:
    # REQ-QLT-022: с --yes вопроса нет, «Отменено» не появляется
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), "--yes")
    assert result.code == 0, result.output
    assert CANCELLED not in result.output


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_after_the_answer_yes_runs_the_steps_in_order(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: проверка, остановка server, DROP, CREATE, pg_restore, запуск server
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), stdin="да\n")
    assert result.code == 0, result.output
    assert_restored_in_order(result, dump)
    assert CANCELLED not in result.output


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_with_the_yes_flag_does_not_ask(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: с --yes тот же порядок без ответа на вводе
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), "--yes")
    assert result.code == 0, result.output
    assert_restored_in_order(result, dump)


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_waits_for_readiness_after_starting_the_server(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: после запуска server ожидание готовности (/ready)
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), "--yes")
    assert result.code == 0, result.output
    assert result.index(starting) < result.index(waiting_ready)


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_recreates_the_alpha_database_owned_by_alpha(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: DROP DATABASE ... WITH (FORCE) и CREATE DATABASE ... OWNER alpha
    dump = make_dump(box)
    result = run_script(box, script, "restore", str(dump), "--yes")
    assert result.code == 0, result.output
    assert dropping(result.calls[result.index(dropping)])
    assert creating(result.calls[result.index(creating)])
    assert result.index(dropping) < result.index(creating)


# ---------------------------------------------------------------------------
# Восстановление, сбой загрузки и пути с пробелами
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_failure_leaves_the_server_stopped(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: загрузка упала: код 1, сообщение с файлом, server не запущен
    dump = make_dump(box, "broken-load.dump")
    result = run_script(
        box, script, "restore", str(dump), "--yes", extra={"FAKE_RESTORE_FAIL": "1"}
    )
    assert result.code == FAILURE, result.output
    assert "broken-load.dump" in result.output
    assert result.has(loading)
    assert result.index(stopping) < result.index(loading)
    assert not result.has(any_up)
    assert not result.has(waiting_ready)
    assert dump.read_bytes() == DUMP


RETRY_ADVICE = ("повторите", "ещё раз", "еще раз", "попробуйте снова", "попробуйте ещё")


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_failure_message_asks_for_another_copy_and_warns_about_partial_data(
    box: Sandbox, script: str
) -> None:
    # REQ-QLT-022: другая копия; запуск «как есть» поднимет частично загруженную базу
    dump = make_dump(box, "broken-load.dump")
    result = run_script(
        box, script, "restore", str(dump), "--yes", extra={"FAKE_RESTORE_FAIL": "1"}
    )
    assert result.code == FAILURE, result.output
    lowered = result.output.lower()
    assert "друг" in lowered, result.output
    assert "частичн" in lowered, result.output
    for advice in RETRY_ADVICE:
        assert advice not in lowered, f"совет повторить той же копией: {advice!r}"


@pytest.mark.parametrize("script", SCRIPTS)
def test_paths_with_spaces_work_for_backup_and_restore(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: пробел в имени каталога и файла
    target = box.root / "my backups" / "копия 1.dump"
    target.parent.mkdir()
    made = run_script(box, script, "backup", str(target))
    assert made.code == 0, made.output
    assert target.read_bytes() == DUMP
    restored = run_script(box, script, "restore", str(target), "--yes")
    assert restored.code == 0, restored.output
    assert_restored_in_order(restored, target)


# ---------------------------------------------------------------------------
# Справка и .gitignore
# ---------------------------------------------------------------------------


def test_start_help_names_backup_and_restore(box: Sandbox) -> None:
    # REQ-QLT-022
    result = run_script(box, "start.sh", "help")
    assert "backup" in result.output
    assert "restore" in result.output


def test_deploy_help_names_backup_and_restore(box: Sandbox) -> None:
    # REQ-QLT-022
    for args in (("help",), ()):
        result = run_script(box, "deploy.sh", *args)
        assert "backup" in result.output, args
        assert "restore" in result.output, args


def test_deploy_backup_and_restore_need_no_domain_or_certificates(box: Sandbox) -> None:
    # REQ-QLT-022: подкоманды работают без домена и без сертификатов
    assert not (box.root / "deploy" / "certs").exists()
    result = run_script(box, "deploy.sh", "backup")
    assert result.code == 0, result.output
    (created,) = backups(box)
    restored = run_script(box, "deploy.sh", "restore", str(created), "--yes")
    assert restored.code == 0, restored.output


def test_backups_directory_stays_out_of_the_repository() -> None:
    # REQ-QLT-022: в .gitignore есть deploy/backups/
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text("utf-8").splitlines()}
    assert lines & {"deploy/backups", "deploy/backups/", "/deploy/backups", "/deploy/backups/"}


# ---------------------------------------------------------------------------
# Полное чтение: обрезанная копия проходит --list, но не проходит pg_restore -f /dev/null
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("flags", [("--yes",), ()], ids=["with-yes-flag", "answered-yes"])
def test_restore_of_a_truncated_copy_leaves_data_alone(
    box: Sandbox, script: str, flags: tuple[str, ...]
) -> None:
    # REQ-QLT-022: обрезанная копия: код 1, имя файла, нет остановки, DROP, CREATE и загрузки
    dump = make_dump(box, "cut.dump")
    result = run_script(
        box,
        script,
        "restore",
        str(dump),
        *flags,
        stdin="" if flags else "да\n",
        extra={"FAKE_TRUNCATED": "1"},
    )
    assert result.code == FAILURE, result.output
    assert "cut.dump" in result.output
    assert result.has(checking)
    assert not result.touched_data()
    assert dump.read_bytes() == DUMP


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_removes_a_truncated_copy(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: --list прошёл бы, но полное чтение не прошло: файл удалён, код 1
    result = run_script(box, script, "backup", extra={"FAKE_TRUNCATED": "1"})
    assert result.code == FAILURE, result.output
    assert result.has(checking)
    assert backups(box) == []


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_check_is_not_just_a_listing(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: проверка читает копию целиком (-f /dev/null) с файлом на стандартном вводе
    result = run_script(box, script, "backup")
    assert result.code == 0, result.output
    check = result.calls[result.index(checking)]
    assert "--list" not in check.args
    assert check.stdin_sha == DUMP_SHA


# ---------------------------------------------------------------------------
# Прерывание backup
# ---------------------------------------------------------------------------

WAIT_SECONDS = 15.0
POLL_SECONDS = 0.05


def dump_started(box: Sandbox) -> bool:
    return any(dumping(call) for call in read_log(box.log))


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize(
    ("interrupt", "explicit"),
    [(signal.SIGINT, False), (signal.SIGTERM, True)],
    ids=["sigint-default-path", "sigterm-given-path"],
)
def test_interrupted_backup_removes_the_unfinished_file(
    box: Sandbox, script: str, interrupt: signal.Signals, *, explicit: bool
) -> None:
    # REQ-QLT-022: Ctrl-C или завершение во время pg_dump: незаконченный файл удалён.
    # Сигнал уходит всей группе процессов, как при Ctrl-C в терминале (bash откладывает ловушку
    # до конца дочернего процесса, поэтому и заглушка pg_dump получает сигнал).
    target = box.root / "unfinished.dump"
    args = ("backup", str(target)) if explicit else ("backup",)
    bash = shutil.which("bash")
    assert bash is not None
    process = subprocess.Popen(  # noqa: S603 — скрипт из репозитория, заглушка docker в PATH
        [bash, f"./{script}", *args],
        cwd=box.root,
        env=box.environment({"FAKE_DUMP_SLEEP": "1"}),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + WAIT_SECONDS
        while not dump_started(box):
            assert time.monotonic() < deadline, "pg_dump не был вызван"
            assert process.poll() is None, "скрипт завершился до pg_dump"
            time.sleep(POLL_SECONDS)
        time.sleep(0.3)  # заглушка успела записать начало дампа и уснула
        os.killpg(process.pid, interrupt)
        process.wait(timeout=WAIT_SECONDS)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    assert process.returncode != 0
    assert not target.exists()
    assert backups(box) == []


# ---------------------------------------------------------------------------
# Путь с ведущим дефисом
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", SCRIPTS)
def test_backup_accepts_a_path_with_a_leading_dash_after_double_dash(
    box: Sandbox, script: str
) -> None:
    # REQ-QLT-022: `backup -- -x.dump`
    result = run_script(box, script, "backup", "--", "-x.dump")
    assert result.code == 0, result.output
    assert (box.root / "-x.dump").read_bytes() == DUMP
    assert backups(box) == []


@pytest.mark.parametrize("script", SCRIPTS)
def test_restore_accepts_a_path_with_a_leading_dash_after_double_dash(
    box: Sandbox, script: str
) -> None:
    # REQ-QLT-022: `restore -- -x.dump --yes`
    dump = make_dump(box, "-x.dump")
    result = run_script(box, script, "restore", "--", "-x.dump", "--yes")
    assert result.code == 0, result.output
    assert_restored_in_order(result, dump)


@pytest.mark.parametrize("script", SCRIPTS)
def test_dash_path_without_double_dash_is_not_taken_for_a_file(box: Sandbox, script: str) -> None:
    # REQ-QLT-022: без `--` строка с дефисом это параметр, а не файл: Docker не вызывается
    make_dump(box, "-x.dump")
    result = run_script(box, script, "restore", "-x.dump", "--yes")
    assert result.code == USAGE_ERROR, result.output
    assert result.calls == ()
