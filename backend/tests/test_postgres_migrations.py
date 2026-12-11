import os
from uuid import uuid4

import psycopg
from alembic import command
from fastapi.testclient import TestClient
from psycopg import sql
import pytest
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.database import expected_schema_heads, migration_config
from app.main import create_app


@pytest.mark.skipif(os.getenv("TEST_POSTGRES_MIGRATIONS") != "1", reason="requires a local PostgreSQL test server")
def test_empty_database_upgrade_constraints_and_recovery(tmp_path, monkeypatch):
    settings = Settings()
    dbname = f"colorreality_test_{uuid4().hex}"
    connect = {
        "host": settings.postgres_host,
        "port": settings.postgres_port,
        "user": settings.postgres_user,
        "password": settings.postgres_password.get_secret_value(),
        "connect_timeout": 5,
        "autocommit": True,
    }
    with psycopg.connect(dbname=settings.postgres_db, **connect) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
        try:
            monkeypatch.setenv("POSTGRES_DB", dbname)
            monkeypatch.setenv("BLOB_ROOT", str(tmp_path))
            with TestClient(create_app()) as client, psycopg.connect(dbname=dbname, **connect) as db:
                assert db.execute("SHOW server_version_num").fetchone()[0].startswith("17")
                assert client.get("/health/live").status_code == 200
                assert client.get("/health/ready").status_code == 503

                previous = "0002_auth_sessions"
                command.upgrade(migration_config(), previous)
                assert client.get("/health/ready").status_code == 503
                existing_account = db.execute(
                    "INSERT INTO public.users (email, password_hash) VALUES ('existing@example.com', 'fixture') RETURNING id"
                ).fetchone()[0]
                command.upgrade(migration_config(), "head")
                command.upgrade(migration_config(), "head")
                heads = {row[0] for row in db.execute("SELECT version_num FROM public.alembic_version")}
                assert heads == expected_schema_heads() == {"0008_miniapp_uploads"}
                assert client.get("/health/ready").status_code == 200
                assert db.execute("SELECT telegram_user_id FROM public.users WHERE id = %s", (existing_account,)).fetchone() == (None,)
                with pytest.raises(psycopg.errors.CheckViolation):
                    db.execute("INSERT INTO public.users (telegram_user_id, email) VALUES (112, 'mixed@example.com')")
                telegram_owner = db.execute("INSERT INTO public.users (telegram_user_id) VALUES (111) RETURNING id").fetchone()[0]
                db.execute("INSERT INTO public.projects (user_id, name) VALUES (%s, 'Keep me')", (telegram_owner,))
                with pytest.raises(IntegrityError):
                    command.downgrade(migration_config(), previous)
                assert db.execute("SELECT name FROM public.projects WHERE user_id = %s", (telegram_owner,)).fetchone() == ("Keep me",)
                assert client.get("/health/ready").status_code == 200
                db.execute("DELETE FROM public.users WHERE id = %s", (telegram_owner,))

                with pytest.raises(psycopg.errors.CheckViolation):
                    db.execute("INSERT INTO public.users (email, password_hash) VALUES ('UPPER@example.test', 'fixture')")
                user_id = db.execute(
                    "INSERT INTO public.users (email, password_hash) VALUES ('owner@example.test', 'fixture') RETURNING id"
                ).fetchone()[0]
                with pytest.raises(psycopg.errors.UniqueViolation):
                    db.execute("INSERT INTO public.users (email, password_hash) VALUES ('owner@example.test', 'fixture')")
                defaults = db.execute(
                    "INSERT INTO public.user_settings (user_id) VALUES (%s) RETURNING theme, onboarding_complete",
                    (user_id,),
                ).fetchone()
                assert defaults == ("system", False)
                with pytest.raises(psycopg.errors.CheckViolation):
                    db.execute("UPDATE public.user_settings SET theme = 'invalid' WHERE user_id = %s", (user_id,))
                with pytest.raises(psycopg.errors.ForeignKeyViolation):
                    db.execute("INSERT INTO public.projects (user_id, name) VALUES (%s, 'Missing owner')", (uuid4(),))
                db.execute("INSERT INTO public.projects (user_id, name) VALUES (%s, 'Example')", (user_id,))
                db.execute("DELETE FROM public.users WHERE id = %s", (user_id,))
                assert db.execute("SELECT count(*) FROM public.user_settings").fetchone() == (0,)
                assert db.execute("SELECT count(*) FROM public.projects").fetchone() == (0,)

                db.execute("UPDATE public.alembic_version SET version_num = 'unknown_revision'")
                assert client.get("/health/ready").status_code == 503
                db.execute("UPDATE public.alembic_version SET version_num = '0008_miniapp_uploads'")
                command.downgrade(migration_config(), "base")
                assert db.execute("SELECT to_regclass('public.projects')").fetchone() == (None,)
                assert client.get("/health/live").status_code == 200
                assert client.get("/health/ready").status_code == 503
                command.upgrade(migration_config(), "head")
                assert client.get("/health/ready").status_code == 200
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))
