import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Barrier
from uuid import UUID, uuid4

import jwt
import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from psycopg import sql

from app.api import accounts as account_api
from app.core.config import Settings
from app.core.database import connect_database, migration_config
from app.main import create_app
from app.schemas.accounts import Credentials
from app.services.accounts import create_account

AUTH = "/api/v1/auth"
SETTINGS = "/api/v1/settings"
PASSWORD = "test-only lengthy passphrase"


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    payload = response.json()
    assert payload["code"] == code
    UUID(payload["request_id"])
    assert response.headers["cache-control"] == "no-store"


@pytest.fixture
def local_settings(tmp_path):
    return Settings(
        app_env="development", postgres_password="unused-password",
        auth_jwt_secret="test-signing-key-not-for-deployment", blob_root=tmp_path,
    )


@pytest.fixture
def integration_settings(monkeypatch, tmp_path):
    if os.getenv("TEST_POSTGRES_MIGRATIONS") != "1":
        pytest.skip("requires a local PostgreSQL test server")
    original = Settings()
    dbname = f"colorreality_auth_{uuid4().hex}"
    with connect_database(original) as admin:
        admin.autocommit = True
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
        try:
            monkeypatch.setenv("POSTGRES_DB", dbname)
            monkeypatch.setenv("BLOB_ROOT", str(tmp_path))
            monkeypatch.setenv("APP_ENV", "development")
            command.upgrade(migration_config(), "head")
            yield Settings()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def credentials(email="alice@example.com", password=PASSWORD):
    return {"email": email, "password": password}


def bearer(pair):
    return {"Authorization": f"Bearer {pair['access_token']}"}


def register(client, email="alice@example.com"):
    response = client.post(f"{AUTH}/register", json=credentials(email))
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    pair = response.json()
    assert pair["token_type"] == "bearer" and pair["expires_in"] == 900
    assert len(pair["refresh_token"]) == 43
    return pair


def refresh(client, pair):
    return client.post(f"{AUTH}/refresh", json={"refresh_token": pair["refresh_token"]})


def test_validation_errors_do_not_echo_passwords(local_settings):
    with TestClient(create_app(local_settings)) as client:
        response = client.post(f"{AUTH}/login", json=credentials("invalid", "sensitive"))
        assert_error(response, 422, "invalid_request")
        assert "sensitive" not in response.text
        assert_error(client.post(f"{AUTH}/register", json=credentials(password="short")), 422, "invalid_request")
        assert_error(client.post(f"{AUTH}/refresh", json={"refresh_token": "bad"}), 422, "invalid_request")
        assert_error(client.get(SETTINGS, headers={"Authorization": "Bearer not-a-token"}), 401, "invalid_credentials")
        assert_error(client.post(f"{AUTH}/logout"), 401, "invalid_credentials")


def test_login_rate_limit_and_window_reset(local_settings, monkeypatch):
    now = 1
    monkeypatch.setattr(account_api, "monotonic", lambda: now)
    monkeypatch.setattr(account_api.AuthService, "login", lambda *_: None)
    with TestClient(create_app(local_settings)) as client:
        for _ in range(10):
            assert_error(client.post(f"{AUTH}/login", json=credentials()), 401, "invalid_credentials")
        response = client.post(f"{AUTH}/login", json=credentials(), headers={"X-Forwarded-For": "198.51.100.9"})
        assert_error(response, 429, "too_many_requests")
        assert response.headers["retry-after"] == "59"
        now = 60
        assert_error(client.post(f"{AUTH}/login", json=credentials()), 401, "invalid_credentials")


def test_accounts_are_normalized_and_settings_are_private(integration_settings):
    with TestClient(create_app(integration_settings)) as client:
        alice = register(client, "Alice@Example.COM")
        bob = register(client, "bob@example.com")
        assert_error(client.post(f"{AUTH}/register", json=credentials()), 409, "account_exists")
        for email, password in (("alice@example.com", "wrong long passphrase"), ("unknown@example.com", PASSWORD)):
            response = client.post(f"{AUTH}/login", json=credentials(email, password))
            assert_error(response, 401, "invalid_credentials")
            assert response.headers["www-authenticate"] == "Bearer"
        response = client.post(f"{AUTH}/login", json=credentials("ALICE@EXAMPLE.COM"))
        assert response.status_code == 200
        assert client.get(SETTINGS, headers=bearer(alice)).json() == {"theme": "system", "onboarding_complete": False}
        response = client.patch(SETTINGS, headers=bearer(alice), json={"theme": "dark", "onboarding_complete": True})
        assert response.status_code == 200
        assert response.json() == {"theme": "dark", "onboarding_complete": True}
        assert response.headers["cache-control"] == "private, no-store"
        assert client.get(SETTINGS, headers=bearer(bob)).json() == {"theme": "system", "onboarding_complete": False}
        assert client.patch(SETTINGS, headers=bearer(alice), json={"onboarding_complete": False}).json() == {
            "theme": "dark", "onboarding_complete": False,
        }
        for invalid in ({}, {"theme": None}, {"onboarding_complete": "true"}, {"user_id": str(uuid4())}):
            assert_error(client.patch(SETTINGS, headers=bearer(alice), json=invalid), 422, "invalid_request")
        with connect_database(integration_settings) as db:
            row = db.execute("SELECT email, password_hash FROM public.users WHERE email = 'alice@example.com'").fetchone()
            assert row["password_hash"].startswith("$argon2id$") and PASSWORD not in row["password_hash"]


def test_production_registration_is_closed_and_operator_accounts_can_log_in(integration_settings):
    production = integration_settings.model_copy(update={"app_env": "production"})
    with TestClient(create_app(production)) as client:
        assert_error(client.post(f"{AUTH}/register", json=credentials()), 403, "registration_disabled")
        with connect_database(production) as db:
            assert db.execute("SELECT count(*) AS total FROM public.users").fetchone()["total"] == 0
            create_account(db, Credentials(**credentials()))
        assert client.post(f"{AUTH}/login", json=credentials()).status_code == 200


def test_rotation_replay_and_logout_revoke_only_the_related_session(integration_settings):
    with TestClient(create_app(integration_settings)) as client:
        first = register(client)
        separate = client.post(f"{AUTH}/login", json=credentials()).json()
        response = refresh(client, first)
        assert response.status_code == 200
        second = response.json()
        assert second["refresh_token"] != first["refresh_token"]
        assert second["access_token"] != first["access_token"]
        assert client.get(SETTINGS, headers=bearer(second)).status_code == 200

        with connect_database(integration_settings) as db:
            digest = sha256(first["refresh_token"].encode()).digest()
            stored = db.execute("SELECT token_hash, used_at FROM public.refresh_tokens WHERE token_hash = %s", (digest,)).fetchone()
            assert stored["token_hash"] == digest and stored["used_at"] is not None

        assert_error(refresh(client, first), 401, "invalid_credentials")
        assert_error(refresh(client, second), 401, "invalid_credentials")
        assert_error(client.get(SETTINGS, headers=bearer(second)), 401, "invalid_credentials")
        assert client.get(SETTINGS, headers=bearer(separate)).status_code == 200
        response = client.post(f"{AUTH}/logout", headers=bearer(separate))
        assert response.status_code == 204 and not response.content
        assert_error(refresh(client, separate), 401, "invalid_credentials")
        assert_error(client.get(SETTINGS, headers=bearer(separate)), 401, "invalid_credentials")


def test_concurrent_refresh_has_one_winner_and_revokes_the_session(integration_settings):
    with TestClient(create_app(integration_settings)) as client:
        first = register(client)
        barrier = Barrier(2, timeout=5)

        def attempt():
            barrier.wait()
            return refresh(client, first)

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: attempt(), range(2)))
        assert sorted(response.status_code for response in responses) == [200, 401]
        winner = next(response.json() for response in responses if response.status_code == 200)
        assert_error(client.get(SETTINGS, headers=bearer(winner)), 401, "invalid_credentials")
        assert_error(refresh(client, winner), 401, "invalid_credentials")


def test_access_tokens_require_correct_scope_signature_and_expiry(integration_settings):
    with TestClient(create_app(integration_settings)) as client:
        pair = register(client)
        base = jwt.decode(pair["access_token"], options={"verify_signature": False})
        key = integration_settings.auth_jwt_secret.get_secret_value()
        exp = datetime.now(UTC) - timedelta(seconds=1)
        for changes, signing_key in (
            ({"exp": exp}, key), ({"aud": "another-api"}, key), ({"iss": "another-issuer"}, key),
            ({"sub": str(uuid4())}, key), ({}, "unrelated-test-key-more-than-32-bytes"),
        ):
            token = jwt.encode(base | changes, signing_key, algorithm="HS256")
            response = client.get(SETTINGS, headers=bearer({"access_token": token}))
            assert_error(response, 401, "invalid_credentials")
