from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Response, status

from app.domain.base import require, value_object
from app.settings import load_database_settings
from app.storage.readiness import PostgresReadinessProbe, ReadinessProbe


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


def create_app(probe: ReadinessProbe) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            probe.close()

    app = FastAPI(
        title="Альфа Шанс — сервер",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )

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

    return app


def build_app() -> FastAPI:
    return create_app(PostgresReadinessProbe(load_database_settings()))
