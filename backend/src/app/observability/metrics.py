"""Метрики процесса в формате Prometheus и окно нагрузки (ADR-0020), без внешних библиотек."""

import threading
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from datetime import datetime, timedelta

from app.domain.base import value_object

BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
WINDOW = timedelta(minutes=5)
WINDOW_LIMIT = 20_000
PERCENTILES = (50, 95)


@value_object
class Load:
    """Нагрузка за окно наблюдения."""

    requests: int
    per_minute: float
    error_share: float
    p50_ms: float
    p95_ms: float


def percentile(sorted_values: list[float], share: int) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, max(0, round(share / 100 * len(sorted_values)) - 1))
    return sorted_values[index]


class Metrics:
    """Счётчики и гистограммы процесса; потокобезопасны."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._requests: Counter[tuple[str, str, int]] = Counter()
        self._buckets: dict[str, list[int]] = {}
        self._sums: defaultdict[str, float] = defaultdict(float)
        self._counts: Counter[str] = Counter()
        self._ticks = 0
        self._failures: Counter[str] = Counter()
        self._window: deque[tuple[datetime, float, int]] = deque(maxlen=WINDOW_LIMIT)

    def observe_request(
        self, method: str, route: str, status: int, seconds: float, at: datetime
    ) -> None:
        with self._guard:
            self._requests[(method, route, status)] += 1
            buckets = self._buckets.setdefault(route, [0] * (len(BUCKETS) + 1))
            buckets[bisect_left(BUCKETS, seconds)] += 1
            self._sums[route] += seconds
            self._counts[route] += 1
            self._window.append((at, seconds, status))

    def count_tick(self) -> None:
        with self._guard:
            self._ticks += 1

    def count_failure(self, step: str) -> None:
        with self._guard:
            self._failures[step] += 1

    def load(self, now: datetime) -> Load:
        with self._guard:
            recent = [(s, st) for at, s, st in self._window if now - at <= WINDOW]
        seconds = sorted(s for s, _ in recent)
        errors = sum(1 for _, st in recent if st >= 500)  # noqa: PLR2004 — класс ответов сервера
        total = len(recent)
        return Load(
            requests=total,
            per_minute=round(total / (WINDOW.total_seconds() / 60), 1),
            error_share=round(errors / total, 4) if total else 0.0,
            p50_ms=round(percentile(seconds, 50) * 1000, 1),
            p95_ms=round(percentile(seconds, 95) * 1000, 1),
        )

    def render(self, extra: Iterable[str]) -> str:
        """Текст метрик: счётчики процесса и строки величин из базы (`extra`)."""
        with self._guard:
            lines = ["# TYPE alpha_http_requests_total counter"]
            for (method, route, status), value in sorted(self._requests.items()):
                labels = f'method="{method}",route="{route}",status="{status}"'
                lines.append(f"alpha_http_requests_total{{{labels}}} {value}")
            lines.append("# TYPE alpha_http_request_duration_seconds histogram")
            for route, buckets in sorted(self._buckets.items()):
                lines.extend(self._histogram(route, buckets))
            lines.append("# TYPE alpha_worker_ticks_total counter")
            lines.append(f"alpha_worker_ticks_total {self._ticks}")
            lines.append("# TYPE alpha_worker_step_failures_total counter")
            for step, value in sorted(self._failures.items()):
                lines.append(f'alpha_worker_step_failures_total{{step="{step}"}} {value}')
        lines.extend(extra)
        return "\n".join(lines) + "\n"

    def _histogram(self, route: str, buckets: list[int]) -> list[str]:
        name = "alpha_http_request_duration_seconds"
        lines = []
        running = 0
        for bound, value in zip(BUCKETS, buckets, strict=False):
            running += value
            lines.append(f'{name}_bucket{{route="{route}",le="{bound}"}} {running}')
        running += buckets[-1]
        lines.append(f'{name}_bucket{{route="{route}",le="+Inf"}} {running}')
        lines.append(f'{name}_sum{{route="{route}"}} {self._sums[route]:.6f}')
        lines.append(f'{name}_count{{route="{route}"}} {self._counts[route]}')
        return lines
