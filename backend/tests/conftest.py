import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from app.settings import parse_database_settings
from app.storage.migrate import run_migrations

ADMIN_URL_VARIABLE = "TEST_DATABASE_URL"


@pytest.fixture
def postgres_engine() -> Iterator[Engine]:
    """Пустая база с применёнными миграциями; удаляется после теста.

    Нужна переменная TEST_DATABASE_URL с адресом сервера (пользователь с правом создавать базы).
    Без неё тесты хранилища пропускаются.
    """
    admin_url = os.environ.get(ADMIN_URL_VARIABLE)
    if not admin_url:
        pytest.skip(f"{ADMIN_URL_VARIABLE} не задана: проверка на настоящей PostgreSQL пропущена")
    name = f"alpha_test_{uuid4().hex[:12]}"
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    test_url = make_url(admin_url).set(database=name)
    run_migrations(parse_database_settings(test_url.render_as_string(hide_password=False)))
    engine = create_engine(test_url)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()
