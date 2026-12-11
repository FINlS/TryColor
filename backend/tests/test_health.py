from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core import readiness
from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="development",
        postgres_password="test-only",
        auth_jwt_secret="test-signing-key-not-for-deployment",
        blob_root=tmp_path,
    )


def available_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "check_database", lambda settings: None)


def assert_not_ready(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["retry-after"] == "3"
    body = response.json()
    assert body["code"] == "service_unavailable"
    assert body["message"] == "A required service is unavailable."
    UUID(body["request_id"])


def test_liveness_is_independent_of_dependencies(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_probe(settings: Settings) -> None:
        pytest.fail("Liveness must not probe dependencies")

    monkeypatch.setattr(readiness, "check_database", unexpected_probe)
    monkeypatch.setattr(readiness, "check_storage", unexpected_probe)
    response = TestClient(create_app(settings)).get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_probes_writable_storage_without_leaving_files(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    available_database(monkeypatch)
    response = TestClient(create_app(settings)).get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["cache-control"] == "no-store"
    assert not list(settings.blob_root.iterdir())


def test_readiness_fails_and_recovers_after_database_failure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline_database(settings: Settings) -> None:
        raise psycopg.OperationalError("private host or credential details")

    monkeypatch.setattr(readiness, "check_database", offline_database)
    with TestClient(create_app(settings)) as client:
        assert_not_ready(client)
        assert client.get("/health/live").status_code == 200
        available_database(monkeypatch)
        assert client.get("/health/ready").status_code == 200


def test_readiness_fails_and_recovers_after_storage_failure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    available_database(monkeypatch)
    settings.blob_root /= "private-volume"
    with TestClient(create_app(settings)) as client:
        assert_not_ready(client)
        settings.blob_root.mkdir()
        assert client.get("/health/ready").status_code == 200


def test_openapi_describes_only_implemented_routes(settings: Settings) -> None:
    paths = TestClient(create_app(settings)).get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/health/live", "/health/ready", "/api/v1/auth/register", "/api/v1/auth/login",
        "/api/v1/auth/refresh", "/api/v1/auth/logout", "/api/v1/settings",
    }
    assert set(paths["/health/ready"]["get"]["responses"]) == {"200", "503"}
    assert paths["/api/v1/settings"]["get"]["security"] == [{"HTTPBearer": []}]
    assert paths["/api/v1/auth/logout"]["post"]["security"] == [{"HTTPBearer": []}]
    assert "security" not in paths["/api/v1/auth/login"]["post"]


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_production_disables_public_api_docs(settings: Settings, path: str) -> None:
    settings.app_env = "production"
    assert TestClient(create_app(settings)).get(path).status_code == 404
