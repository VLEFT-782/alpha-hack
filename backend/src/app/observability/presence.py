"""Кто из сотрудников на связи: последнее обращение к серверу на пользователя, в памяти процесса."""

import threading
from datetime import datetime, timedelta
from uuid import UUID


class PresenceBoard:
    """Сотрудник на связи, если за окно времени его запрос дошёл до сервера (ADR-0020, п. 21)."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._seen: dict[UUID, datetime] = {}

    def touch(self, user_id: UUID, now: datetime) -> None:
        with self._guard:
            self._seen[user_id] = now

    def online(self, now: datetime, window: timedelta) -> int:
        with self._guard:
            return sum(1 for seen in self._seen.values() if now - seen <= window)
