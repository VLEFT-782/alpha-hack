import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.base import BaseHTTPMiddleware

from app.adapters.market_live import LiveMarket
from app.api import bank_api, client_api
from app.application.system import system_state
from app.application.worker import BackgroundWorker
from app.domain.base import InvariantError, require, value_object
from app.observability.http import (
    Observer,
    database_metrics,
    request_id_of,
    request_observer,
    status_payload,
)
from app.observability.logs import BUFFER, configure_logging
from app.observability.metrics import Metrics
from app.settings import load_database_settings
from app.storage.readiness import PostgresReadinessProbe, ReadinessProbe
from app.web.deps import WebDeps
from app.web.limits import request_limiter
from app.web.setup import mount_web

logger = logging.getLogger(__name__)
API_DESCRIPTION = (
    "Прототип цифрового кредитного конвейера для малого бизнеса. "
    "Вход: POST /api/v1/auth/login, затем заголовок Authorization: Bearer <token>. "
    "Человекочитаемое описание: docs/architecture/api.md."
)


@value_object
class HealthResponse:
    status: Literal["ok"]

    def __post_init__(self) -> None:
        require(self.status == "ok", "Неверный результат проверки процесса")


@value_object
class ReadinessResponse:
    status: Literal["ready", "unavailable"]

    def __post_init__(self) -> None:
        require(self.status in {"ready", "unavailable"}, "Неверный результат проверки базы")


@value_object
class WebModule:
    """Веб-часть кабинета: страницы, фоновая загрузка из источников и начальные данные."""

    deps: WebDeps
    worker: BackgroundWorker | None = None
    seed: Callable[[], None] | None = None
    market: LiveMarket | None = None


def _start(web: WebModule) -> None:
    if web.seed is not None:
        try:
            web.seed()
        except SQLAlchemyError:
            logger.warning("Начальные данные не созданы: база пока недоступна")
    if web.worker is not None:
        web.worker.start()
    if web.market is not None:
        web.market.start()


def create_app(
    probe: ReadinessProbe, web: WebModule | None = None, metrics: Metrics | None = None
) -> FastAPI:
    metrics = metrics or Metrics()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if web is not None:
            _start(web)
        try:
            yield
        finally:
            if web is not None and web.worker is not None:
                web.worker.stop()
            if web is not None and web.market is not None:
                web.market.stop()
            probe.close()

    app = FastAPI(
        title="Альфа Шанс — сервер",
        version="0.2.0",
        description=API_DESCRIPTION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )

    if web is not None and web.deps.rt.limiter is not None:
        app.add_middleware(
            BaseHTTPMiddleware, dispatch=request_limiter(web.deps.rt, web.deps.trusted_proxies)
        )
    observer = Observer(metrics=metrics, logs=BUFFER)
    app.state.observer = observer
    app.add_middleware(BaseHTTPMiddleware, dispatch=request_observer(observer))
    _mount_diagnostics(app, probe, web, observer)
    app.include_router(client_api.router)
    app.include_router(bank_api.router)
    app.add_exception_handler(InvariantError, _invariant_error)
    app.add_exception_handler(Exception, _unexpected_error)
    if web is not None:
        mount_web(app, web.deps)
    return app


def _mount_diagnostics(
    app: FastAPI, probe: ReadinessProbe, web: WebModule | None, observer: Observer
) -> None:
    """Проверки процесса и базы, метрики и состояние компонентов: без входа, только агрегаты."""

    @app.get("/health", summary="Доступность процесса", operation_id="health")
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get(
        "/ready",
        summary="Доступность PostgreSQL",
        operation_id="readiness",
        responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
    )
    def readiness(response: Response) -> ReadinessResponse:
        if probe.is_ready():
            return ReadinessResponse(status="ready")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="unavailable")

    @app.get("/metrics", summary="Метрики процесса", operation_id="metrics")
    def metrics_text() -> PlainTextResponse:
        extra = database_metrics(web.deps.rt) if web is not None else []
        return PlainTextResponse(
            observer.metrics.render(extra), media_type="text/plain; version=0.0.4"
        )

    @app.get("/status", summary="Состояние компонентов", operation_id="status")
    def component_status() -> JSONResponse:
        if web is None:
            return JSONResponse({"status": "ok", "components": []})
        return JSONResponse(status_payload(system_state(web.deps.rt)))


def _invariant_error(request: Request, error: Exception) -> Response:
    """Данные не прошли проверку предметной области: API отвечает 422, страница — 400."""
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": str(error)}, status.HTTP_422_UNPROCESSABLE_CONTENT)
    return PlainTextResponse(f"Данные не прошли проверку: {error}", status.HTTP_400_BAD_REQUEST)


def _unexpected_error(request: Request, _error: Exception) -> Response:
    """Непредвиденная ошибка без веб-части: JSON с номером запроса, без сведений об исключении."""
    request_id = request_id_of(request)
    body = {"detail": "Внутренняя ошибка сервера", "request_id": request_id}
    return JSONResponse(body, status.HTTP_500_INTERNAL_SERVER_ERROR, {"X-Request-Id": request_id})


def build_app() -> FastAPI:
    from app.wiring import build_web_module  # noqa: PLC0415 — сборка зависит от окружения процесса

    configure_logging()
    metrics = Metrics()
    return create_app(
        PostgresReadinessProbe(load_database_settings()), build_web_module(metrics), metrics
    )
