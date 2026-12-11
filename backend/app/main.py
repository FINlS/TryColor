from fastapi import FastAPI

from app.api.accounts import account_router
from app.api.errors import install_error_handlers
from app.api.health import health_router
from app.core.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()
    development = settings.app_env == "development"
    app = FastAPI(
        title="ColorReality API",
        version="0.1.0",
        debug=False,
        docs_url="/docs" if development else None,
        redoc_url=None,
        openapi_url="/openapi.json" if development else None,
    )
    app.include_router(health_router(settings))
    app.include_router(account_router(settings))
    install_error_handlers(app)
    return app
