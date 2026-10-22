import logging
import threading
from collections.abc import Callable

from app.application.context import request_scope
from app.application.lifecycle import process_applications
from app.application.runtime import WORKER_NAME, WorkerRuntime
from app.application.sources import process_due_requests

POLL_INTERVAL_SECONDS = 1.0
STOP_TIMEOUT_SECONDS = 10.0
logger = logging.getLogger(__name__)


class BackgroundWorker:
    """Фоновая работа раз в секунду: запросы к реестру и БКИ из очереди в базе, решения по новым
    заявкам и выдача по подписанным. Каждый такт отмечается в базе (сердцебиение), у такта свой
    номер запроса для журнала и аудита."""

    def __init__(
        self,
        runtime: WorkerRuntime,
        interval_seconds: float = POLL_INTERVAL_SECONDS,
        *,
        on_tick: Callable[[], None] | None = None,
        on_failure: Callable[[str], None] | None = None,
    ) -> None:
        self._runtime = runtime
        self._interval = interval_seconds
        self._on_tick = on_tick
        self._on_failure = on_failure
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="source-worker", daemon=True)
        self._ticks = 0
        # Счётчик тактов начинается заново при каждом запуске, а аудит хранится в базе:
        # метка запуска не даёт номеру «worker-12» совпасть с таким же из прошлого запуска.
        self._launch = runtime.ids.new_id().hex[-8:]
        self._failure: str | None = None

    def start(self) -> None:
        try:
            with self._runtime.storage.transaction() as repos:
                repos.heartbeats.start(WORKER_NAME, self._runtime.clock.now())
        except Exception:
            logger.exception("Сердцебиение не записано при старте")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=STOP_TIMEOUT_SECONDS)

    def run_once(self) -> int:
        self._ticks += 1
        self._failure = None
        if self._on_tick is not None:
            self._on_tick()
        with request_scope(f"worker-{self._launch}-{self._ticks}"):
            done = 0 if self._paused() else self._steps()
            self._beat()
        return done

    def _steps(self) -> int:
        return sum(self._safely(step) for step in (process_due_requests, process_applications))

    def _paused(self) -> bool:
        try:
            with self._runtime.storage.transaction() as repos:
                beat = repos.heartbeats.find(WORKER_NAME)
        except Exception:
            logger.exception("Не удалось прочитать паузу фоновой работы")
            return False
        return beat is not None and beat.paused

    def _beat(self) -> None:
        try:
            with self._runtime.storage.transaction() as repos:
                if repos.heartbeats.find(WORKER_NAME) is None:
                    repos.heartbeats.start(WORKER_NAME, self._runtime.clock.now())
                repos.heartbeats.beat(WORKER_NAME, self._runtime.clock.now(), self._failure)
        except Exception:
            logger.exception("Сердцебиение не записано")

    def _safely(self, step: Callable[[WorkerRuntime], int]) -> int:
        """Шаги независимы: сбой загрузки из источников не останавливает решения и выдачу."""
        try:
            return step(self._runtime)
        except Exception as error:
            logger.exception("Сбой фонового шага, продолжаем работу")
            self._failure = f"{step.__name__}: {type(error).__name__}"
            if self._on_failure is not None:
                self._on_failure(step.__name__)
            return 0

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.run_once()
