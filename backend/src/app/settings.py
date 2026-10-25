import ipaddress
import os
from datetime import timedelta

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from app.domain.base import InvariantError, require, value_object
from app.domain.system import OpsConfig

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
DEFAULT_MOCKS_URL = "http://mocks:8001"
TRUE_VALUES = frozenset({"1", "true", "yes"})
SWITCH_ON = frozenset({"1", "true", "yes", "on"})
SWITCH_OFF = frozenset({"0", "false", "no", "off"})
ANY_PROXY = "*"
type Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@value_object
class AiSettings:
    """Подключение модели ИИ (ADR-0021): без адреса модуль выключен."""

    url: str | None
    model: str
    api_key: str | None
    timeout_seconds: int


DEFAULT_AI_MODEL = "local-model"


@value_object
class TrustedProxies:
    """Кому из соединений верен заголовок `X-Forwarded-For`: любому (`*`) или сетям из списка."""

    anyone: bool = False
    networks: tuple[Network, ...] = ()

    def is_trusted(self, address: str) -> bool:
        if self.anyone:
            return True
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            return False
        return any(parsed in network for network in self.networks)


def parse_trusted_proxies(raw: str | None) -> TrustedProxies:
    """`TRUSTED_PROXIES`: пусто, `*` или список адресов и сетей через запятую."""
    text = (raw or "").strip()
    if not text:
        return TrustedProxies()
    items = [item.strip() for item in text.split(",")]
    if ANY_PROXY in items:
        if len(items) > 1:
            raise InvariantError("TRUSTED_PROXIES: «*» нельзя сочетать с другими значениями")
        return TrustedProxies(anyone=True)
    try:
        networks = tuple(ipaddress.ip_network(item, strict=False) for item in items)
    except ValueError:
        raise InvariantError(
            "TRUSTED_PROXIES: допустимы «*» или список адресов и сетей через запятую"
        ) from None
    return TrustedProxies(networks=networks)


def parse_registration_open(raw: str | None) -> bool:
    """`REGISTRATION_OPEN`: открыта ли регистрация (по умолчанию да)."""
    value = (raw or "").strip().lower()
    if raw is None or not value:
        return True
    if value not in SWITCH_ON | SWITCH_OFF:
        raise InvariantError("REGISTRATION_OPEN: допустимы 1, true, yes, on и 0, false, no, off")
    return value in SWITCH_ON


@value_object
class AppSettings:
    database: DatabaseSettings
    registry_url: str
    registry_source: str
    market_source: str
    market_refresh_minutes: int
    bureau_url: str
    cookie_secure: bool
    worker_enabled: bool
    seed_demo: bool
    extended_process: bool
    ops: OpsConfig
    mocks_url: str
    ai: AiSettings
    trusted_proxies: TrustedProxies
    registration_open: bool


def _flag(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in TRUE_VALUES


def _number(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def load_ops_config() -> OpsConfig:
    """Пороги наблюдаемости из окружения; по умолчанию рабочие гипотезы (observability.md)."""
    return OpsConfig(
        heartbeat_stale=timedelta(seconds=_number("HEARTBEAT_STALE_SECONDS", 10)),
        stuck_processing=timedelta(minutes=_number("STUCK_PROCESSING_MINUTES", 5)),
        stuck_signed=timedelta(minutes=_number("STUCK_SIGNED_MINUTES", 2)),
        review_sla=timedelta(minutes=_number("REVIEW_SLA_MINUTES", 30)),
        submissions_per_minute=_number("RATE_SUBMISSIONS_PER_MINUTE", 10),
        messages_per_minute=_number("RATE_MESSAGES_PER_MINUTE", 30),
        requests_per_minute=_number("RATE_REQUESTS_PER_MINUTE", 1200),
        login_per_minute=_number("RATE_LOGIN_PER_MINUTE", 20),
        register_per_minute=_number("RATE_REGISTER_PER_MINUTE", 5),
        lookup_per_minute=_number("RATE_LOOKUP_PER_MINUTE", 15),
        support_presence=timedelta(seconds=_number("SUPPORT_PRESENCE_SECONDS", 120)),
        demo_tools=_flag("DEMO_TOOLS", default=False),
    )


def load_ai_settings() -> AiSettings:
    return AiSettings(
        url=os.environ.get("AI_URL") or None,
        model=os.environ.get("AI_MODEL") or DEFAULT_AI_MODEL,
        api_key=os.environ.get("AI_API_KEY") or None,
        timeout_seconds=_number("AI_TIMEOUT_SECONDS", 10),
    )


REGISTRY_SOURCES = ("mock", "fns")


def parse_registry_source(raw: str | None) -> str:
    """Откуда брать сведения о компании: мок (по умолчанию) или публичный поиск ФНС."""
    value = (raw or "").strip().lower() or REGISTRY_SOURCES[0]
    if value not in REGISTRY_SOURCES:
        raise InvariantError("REGISTRY_SOURCE: допустимы mock и fns")
    return value


MARKET_SOURCES = ("snapshot", "live")


def parse_market_source(raw: str | None) -> str:
    """Программы других банков: брать только снимок (по умолчанию) или собирать вживую."""
    value = (raw or "").strip().lower() or MARKET_SOURCES[0]
    if value not in MARKET_SOURCES:
        raise InvariantError("MARKET_SOURCE: допустимы live и snapshot")
    return value


def load_app_settings() -> AppSettings:
    return AppSettings(
        database=load_database_settings(),
        registry_url=os.environ.get("REGISTRY_URL", DEFAULT_REGISTRY_URL),
        registry_source=parse_registry_source(os.environ.get("REGISTRY_SOURCE")),
        market_source=parse_market_source(os.environ.get("MARKET_SOURCE")),
        market_refresh_minutes=_number("MARKET_REFRESH_MINUTES", 360),
        bureau_url=os.environ.get("BUREAU_URL", DEFAULT_BUREAU_URL),
        cookie_secure=_flag("COOKIE_SECURE", default=False),
        worker_enabled=_flag("WORKER_ENABLED", default=True),
        seed_demo=_flag("SEED_DEMO", default=False),
        extended_process=_flag("PROCESS_EXTENDED", default=True),
        ops=load_ops_config(),
        mocks_url=os.environ.get("MOCKS_URL", DEFAULT_MOCKS_URL),
        ai=load_ai_settings(),
        trusted_proxies=parse_trusted_proxies(os.environ.get("TRUSTED_PROXIES")),
        registration_open=parse_registration_open(os.environ.get("REGISTRATION_OPEN")),
    )
