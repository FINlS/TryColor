from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from hashlib import sha256
import re
from secrets import token_urlsafe
from threading import BoundedSemaphore
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError
from psycopg import Connection

from app.core.config import Settings
from app.core.database import connect_database
from app.repositories import accounts
from app.schemas.accounts import Credentials, TokenPair

_ISSUER = "colorreality"
_AUDIENCE = "colorreality-api"
_ACCESS_SECONDS = 900
_SESSION_DAYS = 30
_PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2, type=Type.ID)
_PASSWORD_SLOTS = BoundedSemaphore(2)


class AccountExists(Exception):
    pass


class PasswordCapacityExceeded(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Identity:
    user_id: UUID
    session_id: UUID


@cache
def _dummy_hash() -> str:
    return _PASSWORDS.hash(token_urlsafe(32))


def create_account(db: Connection, credentials: Credentials) -> UUID:
    if not _PASSWORD_SLOTS.acquire(blocking=False):
        raise PasswordCapacityExceeded
    try:
        password_hash = _PASSWORDS.hash(credentials.password.get_secret_value())
    finally:
        _PASSWORD_SLOTS.release()
    user_id = accounts.create_account(db, credentials.email.lower(), password_hash)
    if user_id is None:
        raise AccountExists
    return user_id


def _digest(refresh: str) -> bytes:
    return sha256(refresh.encode("ascii")).digest()


class AuthService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._secret = settings.auth_jwt_secret.get_secret_value().encode()

    def _issue_tokens(self, db: Connection, identity: Identity) -> TokenPair:
        refresh = token_urlsafe(32)
        accounts.add_refresh_token(db, identity.session_id, _digest(refresh))
        now = datetime.now(UTC)
        access = jwt.encode(
            {"iss": _ISSUER, "aud": _AUDIENCE, "sub": str(identity.user_id),
             "sid": str(identity.session_id), "jti": str(uuid4()), "iat": now,
             "exp": now + timedelta(seconds=_ACCESS_SECONDS)},
            self._secret,
            algorithm="HS256",
        )
        return TokenPair(access_token=access, refresh_token=refresh, expires_in=_ACCESS_SECONDS)

    def _start_session(self, db: Connection, user_id: UUID) -> TokenPair:
        identity = Identity(user_id, uuid4())
        accounts.open_session(db, identity.session_id, user_id, _SESSION_DAYS)
        return self._issue_tokens(db, identity)

    def register(self, credentials: Credentials) -> TokenPair:
        with connect_database(self.settings) as db:
            return self._start_session(db, create_account(db, credentials))

    def login(self, credentials: Credentials) -> TokenPair | None:
        with connect_database(self.settings) as db:
            user = accounts.find_account(db, credentials.email.lower())
            if not _PASSWORD_SLOTS.acquire(blocking=False):
                raise PasswordCapacityExceeded
            try:
                dummy = _dummy_hash()
                candidate = user["password_hash"] if user is not None else dummy
                try:
                    _PASSWORDS.verify(candidate, credentials.password.get_secret_value())
                except VerifyMismatchError:
                    return None
            finally:
                _PASSWORD_SLOTS.release()
            return self._start_session(db, user["id"]) if user is not None else None

    def refresh(self, refresh: str) -> TokenPair | None:
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", refresh) is None:
            return None
        digest = _digest(refresh)
        with connect_database(self.settings) as db:
            session = accounts.lock_refresh_session(db, digest)
            if session is None:
                return None
            session_id = session["id"]
            # Re-read the token in a new statement after locking the session.
            if not accounts.consume_refresh_token(db, digest):
                accounts.revoke_session(db, session_id)
                return None  # Commit the revocation before returning 401.
            return self._issue_tokens(db, Identity(session["user_id"], session_id))

    def authenticate(self, access: str) -> Identity | None:
        if len(access) > 1024:
            return None
        try:
            claims = jwt.decode(
                access, self._secret, algorithms=["HS256"], issuer=_ISSUER, audience=_AUDIENCE,
                options={"require": ["iss", "aud", "sub", "sid", "jti", "iat", "exp"]},
            )
            identity = Identity(UUID(claims["sub"]), UUID(claims["sid"]))
        except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
            return None
        with connect_database(self.settings) as db:
            return identity if accounts.active_session(db, identity.user_id, identity.session_id) else None
