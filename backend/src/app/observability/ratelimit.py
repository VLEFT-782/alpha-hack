"""Ограничение частоты действий: скользящее окно в памяти процесса (ADR-0020)."""

import threading
from collections import defaultdict, deque
from datetime import datetime, timedelta
from math import ceil

WINDOW = timedelta(minutes=1)


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._hits: dict[str, deque[datetime]] = defaultdict(deque)

    def hit(self, key: str, limit: int, now: datetime) -> int | None:
        """Учитывает действие; при превышении лимита возвращает, через сколько секунд повторить."""
        with self._guard:
            hits = self._hits[key]
            while hits and now - hits[0] >= WINDOW:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, ceil((hits[0] + WINDOW - now).total_seconds()))
            hits.append(now)
            return None
