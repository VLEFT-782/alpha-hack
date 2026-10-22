import logging
from typing import Protocol

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.settings import DatabaseSettings

CONNECT_TIMEOUT_SECONDS = 3
POOL_TIMEOUT_SECONDS = 2
STATEMENT_TIMEOUT_MILLISECONDS = 2000
POOL_SIZE = 5
MAX_OVERFLOW = 0


class ReadinessProbe(Protocol):
    def is_ready(self) -> bool: ...

    def close(self) -> None: ...


class PostgresReadinessProbe:
    def __init__(self, settings: DatabaseSettings) -> None:
        self._engine = create_engine(
            settings.url,
            pool_pre_ping=True,
            pool_size=POOL_SIZE,
            max_overflow=MAX_OVERFLOW,
            pool_timeout=POOL_TIMEOUT_SECONDS,
            hide_parameters=True,
            connect_args={
                "connect_timeout": CONNECT_TIMEOUT_SECONDS,
                "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MILLISECONDS}",
            },
        )

    def is_ready(self) -> bool:
        try:
            with self._engine.connect() as connection:
                result = connection.execute(text("SELECT 1")).scalar_one()
                return isinstance(result, int) and result == 1
        except SQLAlchemyError:
            logging.getLogger(__name__).warning("Проверка доступности PostgreSQL не прошла")
            return False

    def close(self) -> None:
        self._engine.dispose()
