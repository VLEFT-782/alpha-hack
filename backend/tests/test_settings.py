import pytest

from app.domain.base import InvariantError
from app.settings import parse_database_settings


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "invalid",
        "sqlite:///local.db",
        "postgresql://localhost/alpha",
        "postgresql+psycopg:///alpha",
        "postgresql+psycopg://localhost",
    ],
)
def test_invalid_configuration_is_rejected_without_disclosure(raw: str | None) -> None:
    # REQ-DEL-005, REQ-QLT-013
    with pytest.raises(InvariantError, match="DATABASE_URL") as error:
        parse_database_settings(raw)
    if raw:
        assert raw not in str(error.value)


def test_postgres_configuration_preserves_connection_parameters() -> None:
    settings = parse_database_settings("postgresql+psycopg://alpha:example-pass@db:5432/alpha")
    assert settings.url.host == "db"
    assert settings.url.database == "alpha"
    assert settings.url.password == "example-pass"  # noqa: S105 — синтетический пароль теста.
