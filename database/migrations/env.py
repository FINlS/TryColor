from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import DatabaseSettings
from app.core.database import database_url


def run_migrations() -> None:
    url = database_url(DatabaseSettings())
    options = {"version_table_schema": "public"}
    if context.is_offline_mode():
        context.configure(url=url, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(url, poolclass=pool.NullPool, connect_args={"connect_timeout": 5})
    with engine.connect() as connection:
        context.configure(connection=connection, **options)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
