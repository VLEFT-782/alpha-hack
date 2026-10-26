import httpx
from sqlalchemy import create_engine

from app.adapters.ai import DisabledAiModel, OpenAiCompatibleModel, new_ai_client
from app.adapters.fns import FnsRegistrySource
from app.adapters.market_live import LiveMarket, MyfinSource
from app.adapters.sources import (
    HttpBureauSource,
    HttpFaultControl,
    HttpRegistrySource,
    new_client,
)
from app.adapters.system import ScryptPasswordHasher, SecureIds, SystemClock
from app.api.application import WebModule
from app.application.demo import ensure_demo_users
from app.application.offers import need_bounds
from app.application.runtime import Runtime, WorkerRuntime
from app.application.worker import BackgroundWorker
from app.catalog.market import StaticMarket, load_market, market_products
from app.catalog.products import load_products
from app.catalog.risk_model import load_risk_model
from app.observability.metrics import Metrics
from app.observability.monitor import InMemorySourceMonitor
from app.observability.presence import PresenceBoard
from app.observability.ratelimit import SlidingWindowLimiter
from app.ports.services import AiModel, RegistrySource
from app.settings import AiSettings, load_app_settings
from app.storage.postgres import PostgresStorage
from app.web.deps import WebDeps
from app.web.render import make_templates

POOL_SIZE = 10
MAX_OVERFLOW = 5
POOL_TIMEOUT_SECONDS = 10


def build_web_module(metrics: Metrics | None = None) -> WebModule:
    """Собирает настоящие адаптеры из окружения: PostgreSQL, часы, хэш пароля, HTTP-источники."""
    settings = load_app_settings()
    engine = create_engine(
        settings.database.url,
        pool_pre_ping=True,
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        hide_parameters=True,
    )
    storage = PostgresStorage(engine)
    clock = SystemClock()
    ids = SecureIds()
    products = load_products()
    snapshot = load_market()
    market: LiveMarket | StaticMarket = (
        LiveMarket(MyfinSource(), snapshot, settings.market_refresh_minutes)
        if settings.market_source == "live"
        else StaticMarket(market_products(snapshot))
    )
    metrics = metrics or Metrics()
    monitor = InMemorySourceMonitor()
    client = new_client()
    faults = HttpFaultControl(settings.mocks_url, client) if settings.ops.demo_tools else None
    runtime = Runtime(
        storage=storage,
        hasher=ScryptPasswordHasher(),
        clock=clock,
        ids=ids,
        own_products=products,
        extended_process=settings.extended_process,
        ops=settings.ops,
        monitor=monitor,
        faults=faults,
        limiter=SlidingWindowLimiter(),
        presence=PresenceBoard(),
        ai=_ai_model(settings.ai),
        risk_model=load_risk_model(),
        market=market,
    )
    worker_runtime = WorkerRuntime(
        storage=storage,
        registry=_registry_source(settings.registry_source, settings.registry_url, client),
        bureau=HttpBureauSource(settings.bureau_url, client),
        clock=clock,
        ids=ids,
        own_products=products,
        market=market,
        extended_process=settings.extended_process,
        ops=settings.ops,
        monitor=monitor,
    )
    deps = WebDeps(
        rt=runtime,
        templates=make_templates(),
        bounds=need_bounds(products),
        cookie_secure=settings.cookie_secure,
        trusted_proxies=settings.trusted_proxies,
        registration_open=settings.registration_open,
    )
    worker = (
        BackgroundWorker(
            worker_runtime, on_tick=metrics.count_tick, on_failure=metrics.count_failure
        )
        if settings.worker_enabled
        else None
    )
    seed = (lambda: _seed(runtime)) if settings.seed_demo else None
    return WebModule(
        deps=deps,
        worker=worker,
        seed=seed,
        market=market if isinstance(market, LiveMarket) else None,
    )


def _registry_source(kind: str, mock_url: str, client: httpx.Client) -> RegistrySource:
    """Мок по умолчанию; публичный поиск ФНС только по явной настройке (ADR-0027)."""
    if kind == "fns":
        return FnsRegistrySource(client)
    return HttpRegistrySource(mock_url, client)


def _ai_model(settings: AiSettings) -> AiModel:
    """Модель ИИ по настройке; без адреса модуль выключен и сеть не используется."""
    if settings.url is None:
        return DisabledAiModel()
    client = new_ai_client(settings.timeout_seconds)
    return OpenAiCompatibleModel(settings.url, settings.model, client, settings.api_key)


def _seed(runtime: Runtime) -> None:
    ensure_demo_users(runtime)
