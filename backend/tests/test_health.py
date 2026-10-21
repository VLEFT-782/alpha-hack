import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.application import create_app


class FakeProbe:
    def __init__(self) -> None:
        self.available = True
        self.calls = 0
        self.closed = False

    def is_ready(self) -> bool:
        self.calls += 1
        return self.available

    def close(self) -> None:
        self.closed = True


def test_health_ignores_database_outage() -> None:
    # REQ-QLT-016: liveness не зависит от PostgreSQL.
    probe = FakeProbe()
    probe.available = False
    with TestClient(create_app(probe)) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert probe.calls == 0


def test_readiness_reports_database_success() -> None:
    # REQ-QLT-016
    probe = FakeProbe()
    with TestClient(create_app(probe)) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    assert probe.calls == 1


def test_readiness_handles_outage_and_recovery() -> None:
    # REQ-QLT-016: ошибка не требует перезапуска процесса.
    probe = FakeProbe()
    probe.available = False
    with TestClient(create_app(probe)) as client:
        failure = client.get("/ready")
        assert failure.status_code == 503
        assert failure.json() == {"status": "unavailable"}
        probe.available = True
        recovered = client.get("/ready")
        assert recovered.status_code == 200
        assert recovered.json() == {"status": "ready"}


def test_shutdown_closes_probe() -> None:
    probe = FakeProbe()
    with TestClient(create_app(probe)):
        assert not probe.closed
    assert probe.closed


def test_openapi_matches_saved_contract() -> None:
    # REQ-QLT-008
    snapshot = Path(__file__).resolve().parents[2] / "docs/architecture/openapi.json"
    with TestClient(create_app(FakeProbe())) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json() == json.loads(snapshot.read_text())
