from tempfile import TemporaryFile

import psycopg

from app.core.config import DatabaseSettings, Settings
from app.core.database import expected_schema_heads


class SchemaNotReady(Exception):
    pass


def check_database(settings: DatabaseSettings) -> None:
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        connect_timeout=2,
        options="-c statement_timeout=2000",
        autocommit=True,
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT version_num FROM public.alembic_version")
            heads = frozenset(version for (version,) in cursor)
            if not heads or heads != expected_schema_heads():
                raise SchemaNotReady


def check_storage(settings: Settings) -> None:
    with TemporaryFile(dir=settings.blob_root, prefix=".readiness-") as probe:
        probe.write(b"ok")
        probe.seek(0)
        if probe.read() != b"ok":
            raise OSError("Unexpected probe result")
