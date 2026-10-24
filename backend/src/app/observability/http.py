"""Номер запроса, журнал обращений и метрики на уровне HTTP (ADR-0020)."""

import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from app.application.context import accepted_request_id, request_scope
from app.application.runtime import Runtime
from app.application.system import SystemState
from app.domain.base import value_object
from app.domain.system import Health
from app.observability.logs import RingBufferHandler
from app.observability.metrics import Metrics

REQUEST_ID_HEADER = "X-Request-Id"
UNMATCHED_ROUTE = "unmatched"
SERVER_ERROR = 500
logger = logging.getLogger("app.http")


@value_object
class Observer:
    """Всё, что собирает наблюдаемость процесса."""

    metrics: Metrics
    logs: RingBufferHandler


def route_of(request: Request) -> str:
    """Шаблон пути вместо самого пути: адреса с номерами не плодят метрики."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else UNMATCHED_ROUTE


def _record(observer: Observer, request: Request, status: int, seconds: float) -> None:
    route = route_of(request)
    observer.metrics.observe_request(request.method, route, status, seconds, datetime.now(UTC))
    level = logging.ERROR if status >= SERVER_ERROR else logging.INFO
    logger.log(
        level,
        "%s %s -> %s",
        request.method,
        route,
        status,
        extra={
            "method": request.method,
            "route": route,
            "status": status,
            "duration_ms": round(seconds * 1000, 1),
        },
    )


def request_observer(
    observer: Observer,
) -> Callable[[Request, RequestResponseEndpoint], Awaitable[Response]]:
    """Посредник: номер запроса в контексте и заголовке ответа, журнал и метрики запросов."""

    async def dispatch(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = accepted_request_id(request.headers.get(REQUEST_ID_HEADER))
        request.state.request_id = request_id
        started = time.perf_counter()
        status = SERVER_ERROR
        with request_scope(request_id):
            try:
                response = await call_next(request)
                status = response.status_code
            except Exception:
                logger.exception("Непредвиденная ошибка при обработке запроса")
                raise
            finally:
                _record(observer, request, status, time.perf_counter() - started)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response

    return dispatch


def request_id_of(request: Request) -> str:
    """Номер запроса, который назван клиенту на странице ошибки."""
    value = getattr(request.state, "request_id", None)
    return value if isinstance(value, str) else accepted_request_id(None)


def status_payload(state: SystemState) -> dict[str, object]:
    return {
        "status": state.overall.value,
        "components": [
            {
                "name": c.name,
                "title": c.title,
                "status": c.health.value,
                "detail": c.detail,
                "last_ok_at": c.last_ok_at.isoformat() if c.last_ok_at else None,
            }
            for c in state.components
        ],
    }


def database_metrics(rt: Runtime) -> list[str]:
    """Строки метрик из базы: заявки, очереди, сердцебиение, аудит, зависшие."""
    from app.application.runtime import WORKER_NAME  # noqa: PLC0415
    from app.domain.credit import ApplicationStatus  # noqa: PLC0415

    now = rt.clock.now()
    lines: list[str] = []
    try:
        with rt.storage.transaction() as repos:
            by_status = repos.monitor.applications_by_status()
            queues = repos.monitor.source_queues()
            audit = repos.monitor.audit_by_action()
            beat = repos.heartbeats.find(WORKER_NAME)
            stuck = {
                ApplicationStatus.IN_PROCESSING: repos.monitor.count_stuck(
                    ApplicationStatus.IN_PROCESSING, now - rt.ops.stuck_processing
                ),
                ApplicationStatus.SIGNED: repos.monitor.count_stuck(
                    ApplicationStatus.SIGNED, now - rt.ops.stuck_signed
                ),
            }
    except Exception:  # noqa: BLE001 — метрики процесса отдаются и при недоступной базе
        logger.warning("Метрики из базы недоступны")
        return ["# метрики из базы недоступны"]
    lines.append("# TYPE alpha_applications gauge")
    lines.extend(f'alpha_applications{{status="{s}"}} {n}' for s, n in sorted(by_status))
    lines.append("# TYPE alpha_source_queue_depth gauge")
    lines.append("# TYPE alpha_source_queue_oldest_seconds gauge")
    for queue in queues:
        age = (
            0
            if queue.oldest_created_at is None
            else int((now - queue.oldest_created_at).total_seconds())
        )
        lines.append(f'alpha_source_queue_depth{{source="{queue.source.value}"}} {queue.depth}')
        lines.append(f'alpha_source_queue_oldest_seconds{{source="{queue.source.value}"}} {age}')
    lines.append("# TYPE alpha_worker_heartbeat_age_seconds gauge")
    beat_age = -1 if beat is None else int((now - beat.last_tick_at).total_seconds())
    lines.append(f"alpha_worker_heartbeat_age_seconds {beat_age}")
    lines.append("# TYPE alpha_stuck_applications gauge")
    lines.extend(f'alpha_stuck_applications{{status="{s.value}"}} {n}' for s, n in stuck.items())
    lines.append("# TYPE alpha_audit_events_total counter")
    lines.extend(f'alpha_audit_events_total{{action="{a}"}} {n}' for a, n in sorted(audit))
    return lines


def overall_text(health: Health) -> str:
    return {Health.OK: "работает", Health.DEGRADED: "с перебоями", Health.DOWN: "не работает"}[
        health
    ]
