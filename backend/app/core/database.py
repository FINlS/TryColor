from functools import cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
import psycopg
from psycopg.rows import dict_row
from sqlalchemy import URL

from app.core.config import DatabaseSettings


def migration_config() -> Config:
    return Config(Path(__file__).resolve().parents[2] / "alembic.ini")


@cache
def expected_schema_heads() -> frozenset[str]:
    return frozenset(ScriptDirectory.from_config(migration_config()).get_heads())


def database_url(settings: DatabaseSettings) -> URL:
    return URL.create(
        "postgresql+psycopg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


def connect_database(settings: DatabaseSettings):
    return psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        connect_timeout=3,
        options="-c statement_timeout=5000",
        row_factory=dict_row,
    )
