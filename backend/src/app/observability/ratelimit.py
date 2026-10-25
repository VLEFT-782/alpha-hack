"""Ограничение частоты действий: скользящее окно в памяти процесса (ADR-0020)."""

import threading
from collections import defaultdict, deque
from datetime import datetime, timedelta
from math import ceil

WINDOW = timedelta(minutes=1)
PURGE_EVERY = 1000


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._hits: dict[str, deque[datetime]] = defaultdict(deque)
        self._calls = 0

    def hit(self, key: str, limit: int, now: datetime) -> int | None:
        """Учитывает действие; при превышении лимита возвращает, через сколько секунд повторить."""
        with self._guard:
            self._calls += 1
            if self._calls % PURGE_EVERY == 0:
                self._purge(now)
            hits = self._hits[key]
            while hits and now - hits[0] >= WINDOW:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, ceil((hits[0] + WINDOW - now).total_seconds()))
            hits.append(now)
            return None

    def _purge(self, now: datetime) -> None:
        """Забывает адреса, от которых давно ничего не приходило: память не растёт без предела."""
        stale = [key for key, hits in self._hits.items() if not hits or now - hits[-1] >= WINDOW]
        for key in stale:
            del self._hits[key]
