"""Журнал, метрики, ограничение частоты и учёт источников: ADR-0020, observability.md."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from app.application.context import request_scope
from app.domain.facts import SourceKind
from app.observability.logs import (
    JsonFormatter,
    RequestIdFilter,
    RingBufferHandler,
    mask,
)
from app.observability.metrics import Metrics, percentile
from app.observability.monitor import InMemorySourceMonitor
from app.observability.ratelimit import SlidingWindowLimiter

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)


def record(message: str, level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord("app.test", level, __file__, 1, message, None, None)


@pytest.mark.parametrize(
    ("raw", "forbidden"),
    [
        ("Вход anna@example.ru не удался", "anna@example.ru"),
        ("Телефон +7 900 000-00-00 указан", "900 000"),
        ("Компания 7701000019 найдена", "7701000019"),
        ("ИП 770100001107 найден", "770100001107"),
    ],
)
def test_personal_data_is_masked(raw: str, forbidden: str) -> None:
    masked = mask(raw)
    assert forbidden not in masked
    assert "***" in masked


def test_short_numbers_and_words_are_not_masked() -> None:
    text = "Заявок 12, лимит 5000 за 24 мес."
    assert mask(text) == text


def test_log_line_is_json_with_request_id_and_masked_message() -> None:
    entry = record("Запрос anna@example.ru")
    with request_scope("req-json"):
        RequestIdFilter().filter(entry)
    parsed = json.loads(JsonFormatter().format(entry))
    assert parsed["request_id"] == "req-json"
    assert parsed["level"] == "INFO"
    assert "anna@example.ru" not in parsed["message"]
    assert {"at", "logger", "message"} <= parsed.keys()


def test_explicit_request_id_on_a_record_is_not_overwritten() -> None:
    entry = record("после запроса")
    setattr(entry, "request_id", "kept")  # noqa: B010 — поле добавляет фильтр журнала
    RequestIdFilter().filter(entry)
    assert getattr(entry, "request_id", None) == "kept"


def test_ring_buffer_keeps_the_last_records_and_finds_by_request_id() -> None:
    handler = RingBufferHandler(size=3)
    for number in range(5):
        entry = record(f"строка {number}")
        setattr(entry, "request_id", "odd" if number % 2 else "even")  # noqa: B010
        handler.emit(entry)
    assert [e["message"] for e in handler.entries()] == ["строка 2", "строка 3", "строка 4"]
    assert [e["message"] for e in handler.by_request("odd")] == ["строка 3"]


def test_problems_are_warnings_and_errors_newest_first() -> None:
    handler = RingBufferHandler()
    for text, level in (("ok", logging.INFO), ("a", logging.WARNING), ("b", logging.ERROR)):
        handler.emit(record(text, level))
    assert [e["message"] for e in handler.problems(10)] == ["b", "a"]


def test_exception_text_is_masked_in_the_journal() -> None:
    error = RuntimeError("у клиента anna@example.ru ошибка")
    entry = logging.LogRecord(
        "t", logging.ERROR, __file__, 1, "сбой", None, (RuntimeError, error, None)
    )
    assert "anna@example.ru" not in json.loads(JsonFormatter().format(entry))["message"]


def test_percentile_of_empty_and_ordered_values() -> None:
    assert percentile([], 95) == 0.0
    values = [float(n) for n in range(1, 101)]
    assert percentile(values, 50) == 50.0
    assert percentile(values, 95) == 95.0


def test_metrics_render_requests_histograms_ticks_and_failures() -> None:
    metrics = Metrics()
    metrics.observe_request("GET", "/health", 200, 0.02, NOW)
    metrics.observe_request("GET", "/health", 200, 7.0, NOW)
    metrics.observe_request("POST", "/login", 500, 0.3, NOW)
    metrics.count_tick()
    metrics.count_failure("process_due_requests")
    text = metrics.render(['alpha_applications{status="approved"} 1'])
    assert 'alpha_http_requests_total{method="GET",route="/health",status="200"} 2' in text
    assert 'alpha_http_request_duration_seconds_bucket{route="/health",le="0.025"} 1' in text
    assert 'alpha_http_request_duration_seconds_bucket{route="/health",le="+Inf"} 2' in text
    assert "alpha_worker_ticks_total 1" in text
    assert 'alpha_worker_step_failures_total{step="process_due_requests"} 1' in text
    assert 'alpha_applications{status="approved"} 1' in text
    assert text.endswith("\n")


def test_load_window_counts_recent_requests_and_error_share() -> None:
    metrics = Metrics()
    metrics.observe_request("GET", "/old", 200, 0.1, NOW - timedelta(minutes=30))
    for seconds, status in ((0.1, 200), (0.2, 200), (0.3, 200), (0.4, 500)):
        metrics.observe_request("GET", "/x", status, seconds, NOW)
    load = metrics.load(NOW)
    assert load.requests == 4
    assert load.error_share == 0.25
    assert load.p95_ms == 400.0
    assert load.per_minute == 0.8


def test_rate_limiter_blocks_after_the_limit_and_recovers() -> None:
    limiter = SlidingWindowLimiter()
    assert limiter.hit("user", 2, NOW) is None
    assert limiter.hit("user", 2, NOW + timedelta(seconds=1)) is None
    wait = limiter.hit("user", 2, NOW + timedelta(seconds=2))
    assert wait is not None
    assert 1 <= wait <= 60
    assert limiter.hit("other", 2, NOW) is None
    assert limiter.hit("user", 2, NOW + timedelta(seconds=61)) is None


def test_source_monitor_counts_only_calls_in_the_window() -> None:
    monitor = InMemorySourceMonitor()
    monitor.record(SourceKind.REGISTRY, NOW - timedelta(minutes=10), ok=False)
    monitor.record(SourceKind.REGISTRY, NOW - timedelta(minutes=1), ok=True)
    monitor.record(SourceKind.BUREAU, NOW - timedelta(seconds=5), ok=False)
    calls = {c.source: c for c in monitor.calls(NOW - timedelta(minutes=5))}
    assert (calls[SourceKind.REGISTRY].successes, calls[SourceKind.REGISTRY].failures) == (1, 0)
    assert calls[SourceKind.BUREAU].failures == 1
    assert calls[SourceKind.BUREAU].last_success_at is None


def test_load_summary_reports_percentiles_and_errors() -> None:
    from app.observability.loadtest import Sample, summary  # noqa: PLC0415

    samples = [Sample(name="login", seconds=0.01 * n, ok=n != 5) for n in range(1, 11)]
    text = summary(samples, users=2, seconds=1.5)
    assert "запросов: 10" in text
    assert "ошибок: 1" in text
    assert "p95" in text
    assert "login: 10 запросов" in text
