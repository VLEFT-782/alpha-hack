import os

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from app.domain.base import InvariantError, require, value_object

DATABASE_DRIVER = "postgresql+psycopg"
CONFIGURATION_ERROR = "DATABASE_URL должен задавать PostgreSQL через psycopg, хост и базу"


@value_object
class DatabaseSettings:
    url: URL

    def __post_init__(self) -> None:
        require(self.url.drivername == DATABASE_DRIVER, CONFIGURATION_ERROR)
        require(bool(self.url.host) and bool(self.url.database), CONFIGURATION_ERROR)


def parse_database_settings(raw: str | None) -> DatabaseSettings:
    if not raw:
        raise InvariantError(CONFIGURATION_ERROR)
    try:
        url = make_url(raw)
    except (ArgumentError, ValueError):
        # Исключение парсера может содержать секрет из исходного URL.
        raise InvariantError(CONFIGURATION_ERROR) from None
    return DatabaseSettings(url=url)


def load_database_settings() -> DatabaseSettings:
    return parse_database_settings(os.environ.get("DATABASE_URL"))
