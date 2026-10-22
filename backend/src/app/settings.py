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


DEFAULT_REGISTRY_URL = "http://mocks:8001"
DEFAULT_BUREAU_URL = "http://mocks:8001"
TRUE_VALUES = frozenset({"1", "true", "yes"})


@value_object
class AppSettings:
    database: DatabaseSettings
    registry_url: str
    bureau_url: str
    cookie_secure: bool
    worker_enabled: bool
    seed_demo: bool
    extended_process: bool


def _flag(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in TRUE_VALUES


def load_app_settings() -> AppSettings:
    return AppSettings(
        database=load_database_settings(),
        registry_url=os.environ.get("REGISTRY_URL", DEFAULT_REGISTRY_URL),
        bureau_url=os.environ.get("BUREAU_URL", DEFAULT_BUREAU_URL),
        cookie_secure=_flag("COOKIE_SECURE", default=False),
        worker_enabled=_flag("WORKER_ENABLED", default=True),
        seed_demo=_flag("SEED_DEMO", default=False),
        extended_process=_flag("PROCESS_EXTENDED", default=False),
    )
