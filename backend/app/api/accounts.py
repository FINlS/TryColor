from threading import Lock
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import ApiError, error_models, unauthorized
from app.core.config import Settings
from app.core.database import connect_database
from app.repositories import accounts
from app.schemas.accounts import AccountSettings, Credentials, RefreshRequest, SettingsPatch, TokenPair
from app.services.accounts import AccountExists, AuthService, Identity, PasswordCapacityExceeded


class LoginLimiter:
    """One-minute windows for the single-process pilot, with bounded client state."""

    def __init__(self):
        self._lock = Lock()
        self._bucket = -1
        self._clients: dict[str, int] = {}
        self._total = 0

    def check(self, request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        with self._lock:
            now = int(monotonic())
            bucket = now // 60
            if bucket != self._bucket:
                self._bucket = bucket
                self._clients.clear()
                self._total = 0
            count = self._clients.get(client, 0)
            if count >= 10 or self._total >= 60:
                raise ApiError(429, "too_many_requests", "Too many authentication attempts.", {"Retry-After": str(60 - now % 60)})
            self._clients[client] = count + 1
            self._total += 1


def account_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/api/v1", responses=error_models(503))
    auth = AuthService(settings)
    limiter = LoginLimiter()
    bearer = HTTPBearer(auto_error=False)

    def require_identity(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Identity:
        if credentials is None:
            raise unauthorized()
        identity = auth.authenticate(credentials.credentials)
        if identity is None:
            raise unauthorized()
        return identity

    CurrentAccount = Annotated[Identity, Depends(require_identity)]

    def password_busy() -> ApiError:
        return ApiError(503, "service_unavailable", "Authentication is busy. Try again shortly.", {"Retry-After": "3"})

    @router.post("/auth/register", status_code=201, tags=["auth"], responses=error_models(403, 409, 422, 429))
    def register(credentials: Credentials, request: Request, response: Response) -> TokenPair:
        if settings.app_env != "development":
            raise ApiError(403, "registration_disabled", "Public registration is not available.")
        limiter.check(request)
        response.headers["Cache-Control"] = "no-store"
        try:
            return auth.register(credentials)
        except AccountExists:
            raise ApiError(409, "account_exists", "An account with this email already exists.") from None
        except PasswordCapacityExceeded:
            raise password_busy() from None

    @router.post("/auth/login", tags=["auth"], responses=error_models(401, 422, 429))
    def login(credentials: Credentials, request: Request, response: Response) -> TokenPair:
        limiter.check(request)
        try:
            pair = auth.login(credentials)
        except PasswordCapacityExceeded:
            raise password_busy() from None
        if pair is None:
            raise unauthorized()
        response.headers["Cache-Control"] = "no-store"
        return pair

    @router.post("/auth/refresh", tags=["auth"], responses=error_models(401, 422))
    def refresh(body: RefreshRequest, response: Response) -> TokenPair:
        pair = auth.refresh(body.refresh_token.get_secret_value())
        if pair is None:
            raise unauthorized()
        response.headers["Cache-Control"] = "no-store"
        return pair

    @router.post("/auth/logout", status_code=204, tags=["auth"], responses=error_models(401))
    def logout(identity: CurrentAccount) -> Response:
        with connect_database(settings) as db:
            accounts.revoke_session(db, identity.session_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.get("/settings", tags=["settings"], responses=error_models(401))
    def get_settings(identity: CurrentAccount, response: Response) -> AccountSettings:
        with connect_database(settings) as db:
            row = accounts.get_settings(db, identity.user_id)
        if row is None:
            raise unauthorized()
        response.headers["Cache-Control"] = "private, no-store"
        return AccountSettings.model_validate(row)

    @router.patch("/settings", tags=["settings"], responses=error_models(401, 422))
    def patch_settings(body: SettingsPatch, identity: CurrentAccount, response: Response) -> AccountSettings:
        with connect_database(settings) as db:
            row = accounts.update_settings(db, identity.user_id, body.theme, body.onboarding_complete)
        if row is None:
            raise unauthorized()
        response.headers["Cache-Control"] = "private, no-store"
        return AccountSettings.model_validate(row)

    return router
