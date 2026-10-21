import logging
import threading

from app.application.runtime import WorkerRuntime
from app.application.sources import process_due_requests

POLL_INTERVAL_SECONDS = 1.0
STOP_TIMEOUT_SECONDS = 10.0
logger = logging.getLogger(__name__)


class BackgroundWorker:
    """Фоновая загрузка из реестра и БКИ: берёт готовые запросы из очереди в базе раз в секунду."""

    def __init__(
        self, runtime: WorkerRuntime, interval_seconds: float = POLL_INTERVAL_SECONDS
    ) -> None:
        self._runtime = runtime
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="source-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=STOP_TIMEOUT_SECONDS)

    def run_once(self) -> int:
        return process_due_requests(self._runtime)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.run_once()
            except Exception:
                logger.exception("Сбой фоновой загрузки, продолжаем работу")
