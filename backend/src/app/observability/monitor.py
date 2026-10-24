"""Учёт ответов внешних источников в памяти процесса: для страницы системы и `/status`."""

import threading
from collections import defaultdict, deque
from datetime import datetime

from app.domain.facts import SourceKind
from app.domain.system import SourceCalls

KEPT_CALLS = 200


class InMemorySourceMonitor:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._calls: dict[SourceKind, deque[tuple[datetime, bool]]] = defaultdict(
            lambda: deque(maxlen=KEPT_CALLS)
        )

    def record(self, source: SourceKind, at: datetime, *, ok: bool) -> None:
        with self._guard:
            self._calls[source].append((at, ok))

    def calls(self, since: datetime) -> tuple[SourceCalls, ...]:
        with self._guard:
            snapshot = {kind: tuple(items) for kind, items in self._calls.items()}
        result = []
        for kind in (SourceKind.REGISTRY, SourceKind.BUREAU):
            recent = [(at, ok) for at, ok in snapshot.get(kind, ()) if at >= since]
            good = [at for at, ok in recent if ok]
            bad = [at for at, ok in recent if not ok]
            result.append(
                SourceCalls(
                    source=kind,
                    successes=len(good),
                    failures=len(bad),
                    last_success_at=max(good, default=None),
                    last_failure_at=max(bad, default=None),
                )
            )
        return tuple(result)
