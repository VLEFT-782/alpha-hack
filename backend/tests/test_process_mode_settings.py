"""Режим процесса задаётся окружением; по умолчанию включён расширенный (для показа)."""

import pytest

from app.settings import load_app_settings

DATABASE_URL = "postgresql+psycopg://alpha@localhost:5432/alpha"


@pytest.fixture(autouse=True)
def database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)


def test_extended_process_is_on_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROCESS_EXTENDED", raising=False)
    assert load_app_settings().extended_process is True


def test_specification_mode_is_selected_explicitly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROCESS_EXTENDED", "0")
    assert load_app_settings().extended_process is False
