import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.settings import DatabaseSettings, load_database_settings

MIGRATIONS_DIRECTORY = Path(__file__).with_name("migrations")
MIGRATION_LOCK_KEY = 7_204_100_001


def alembic_config(script_location: Path = MIGRATIONS_DIRECTORY) -> Config:
    config = Config()
    config.set_main_option("script_location", str(script_location))
    return config


def run_migrations(settings: DatabaseSettings) -> None:
    """Применяет миграции до последней; блокировка не даёт двум экземплярам мигрировать вместе."""
    engine = create_engine(settings.url, hide_parameters=True)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY}
            )
            config = alembic_config()
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    run_migrations(load_database_settings())
    logging.getLogger(__name__).info("Миграции применены")


if __name__ == "__main__":
    main()
