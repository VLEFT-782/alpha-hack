"""Замер нагрузки: одновременные пользователи проходят регистрацию, вход и чтение (ADR-0020).

Запуск из backend/: `python -m app.observability.loadtest --base-url http://127.0.0.1:18000
--users 20 --polls 5`. Печатает число запросов, ошибки, p50 и p95. Это замер на одной машине с
моками источников, а не обещание производительности.
"""

import argparse
import threading
import time
from collections.abc import Callable
from uuid import uuid4

import httpx

from app.domain.base import value_object
from app.observability.metrics import percentile

PASSWORD = "example-load-password"  # noqa: S105 — синтетический пароль замера
TIMEOUT_SECONDS = 30.0
OK_FROM, OK_BELOW = 200, 400


@value_object
class Sample:
    name: str
    seconds: float
    ok: bool


def _timed(name: str, call: Callable[[], httpx.Response], samples: list[Sample]) -> httpx.Response:
    started = time.perf_counter()
    try:
        response = call()
        ok = OK_FROM <= response.status_code < OK_BELOW
    except httpx.HTTPError:
        samples.append(Sample(name=name, seconds=time.perf_counter() - started, ok=False))
        raise
    samples.append(Sample(name=name, seconds=time.perf_counter() - started, ok=ok))
    return response


def _user_path(base_url: str, polls: int, samples: list[Sample], guard: threading.Lock) -> None:
    mine: list[Sample] = []
    email = f"load-{uuid4().hex[:12]}@example.ru"
    body = {
        "email": email,
        "password": PASSWORD,
        "last_name": "Нагрузкин",
        "first_name": "Тест",
        "patronymic": "Тестович",
        "phone": "+7 900 000-00-00",
        "personal_data_consent": True,
    }
    try:
        with httpx.Client(base_url=base_url, timeout=TIMEOUT_SECONDS) as client:
            registered = _timed(
                "register", lambda: client.post("/api/v1/auth/register", json=body), mine
            )
            token = registered.json().get("token", "")
            auth = {"Authorization": f"Bearer {token}"}
            _timed(
                "login",
                lambda: client.post(
                    "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
                ),
                mine,
            )
            for _ in range(polls):
                _timed("companies", lambda: client.get("/api/v1/companies", headers=auth), mine)
                _timed("status", lambda: client.get("/status"), mine)
    except (httpx.HTTPError, ValueError):
        pass
    with guard:
        samples.extend(mine)


def run(base_url: str, users: int, polls: int) -> list[Sample]:
    samples: list[Sample] = []
    guard = threading.Lock()
    threads = [
        threading.Thread(target=_user_path, args=(base_url, polls, samples, guard))
        for _ in range(users)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return samples


def _line(label: str, values: list[float]) -> str:
    p50, p95 = percentile(values, 50) * 1000, percentile(values, 95) * 1000
    return f"{label}: {len(values)} запросов, p50 {p50:.0f} мс, p95 {p95:.0f} мс"


def summary(samples: list[Sample], users: int, seconds: float) -> str:
    errors = sum(1 for s in samples if not s.ok)
    head = (
        f"Пользователей: {users}, запросов: {len(samples)}, ошибок: {errors}, "
        f"время: {seconds:.1f} с"
    )
    lines = [head, _line("Общее", sorted(s.seconds for s in samples))]
    names = sorted({s.name for s in samples})
    lines.extend(
        "  " + _line(name, sorted(s.seconds for s in samples if s.name == name)) for name in names
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Замер нагрузки на сервер")
    parser.add_argument("--base-url", default="http://127.0.0.1:18000")
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--polls", type=int, default=5)
    args = parser.parse_args()
    started = time.perf_counter()
    samples = run(args.base_url, args.users, args.polls)
    print(summary(samples, args.users, time.perf_counter() - started))  # noqa: T201 — вывод замера


if __name__ == "__main__":
    main()
