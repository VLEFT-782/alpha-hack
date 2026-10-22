from alembic import context

from app.storage.tables import metadata


def run_migrations() -> None:
    """Миграции идут по соединению, которое передаёт app.storage.migrate (с блокировкой)."""
    connection = context.config.attributes.get("connection")
    if connection is None:
        raise RuntimeError("Миграции запускаются через python -m app.storage.migrate")
    context.configure(connection=connection, target_metadata=metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


run_migrations()
