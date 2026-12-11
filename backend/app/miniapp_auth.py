"""Telegram launch-data validation and short-lived, purpose-bound app sessions."""

from hashlib import sha256
import hmac
import json
import re
from time import time
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

import jwt

INIT_DATA_LIMIT = 8192
_INIT_MAX_AGE = 300
_SESSION_AGE = 3600
_AUDIENCE = "colorreality-telegram-miniapp"


def public_miniapp_url(settings, *, revision=None, surface=None):
    configured = settings.mini_app_public_url if settings is not None else None
    if not configured:
        return None
    base = configured.rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.path or "?" in base or "#" in base or "\\" in base or url.netloc.endswith(":")
            or any(ch.isspace() or ord(ch) < 32 for ch in base)):
        raise ValueError("MINI_APP_PUBLIC_URL must be a public HTTPS origin without a path.")
    _ = url.port  # Reject a malformed or out-of-range explicit port.
    if revision is None:
        return base + "/miniapp/"
    query = {"photo": str(revision)}
    if surface is not None:
        query["surface"] = str(surface)
    return base + "/miniapp/?" + urlencode(query)


class MiniAppAuth:
    def __init__(self, bot_token: str):
        token = bot_token.encode("ascii")
        self._telegram_key = hmac.digest(b"WebAppData", token, sha256)
        self._session_key = hmac.digest(b"ColorReality/MiniApp/session/v1", token, sha256)

    def telegram_user(self, raw: bytes) -> int:
        if not 0 < len(raw) <= INIT_DATA_LIMIT:
            raise ValueError("Invalid launch data")
        fields = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True,
                           encoding="utf-8", errors="strict", max_num_fields=40)
        params = dict(fields)
        if len(fields) != len(params) or any(
            not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or any(ch in value for ch in "\r\n\0")
            for key, value in fields
        ):
            raise ValueError("Invalid launch data")
        signed_hash = params.pop("hash", "")
        if not re.fullmatch(r"[a-f0-9]{64}", signed_hash):
            raise ValueError("Invalid launch signature")
        data = "\n".join(f"{key}={params[key]}" for key in sorted(params)).encode("utf-8")
        if not hmac.compare_digest(hmac.digest(self._telegram_key, data, sha256).hex(), signed_hash):
            raise ValueError("Invalid launch signature")

        stamp = params.get("auth_date", "")
        if not re.fullmatch(r"[0-9]{1,12}", stamp) or not -30 <= time() - int(stamp) <= _INIT_MAX_AGE:
            raise ValueError("Expired launch data")
        user = json.loads(params.get("user", "null"))
        user_id = user.get("id") if isinstance(user, dict) else None
        if type(user_id) is not int or not 0 < user_id < 2**52 or user.get("is_bot"):
            raise ValueError("Missing Telegram user")
        return user_id

    def issue(self, owner: UUID) -> str:
        now = int(time())
        return jwt.encode({"sub": str(owner), "iat": now, "exp": now + _SESSION_AGE, "aud": _AUDIENCE},
                          self._session_key, algorithm="HS256")

    def owner(self, access: str) -> UUID:
        if not 0 < len(access) <= 1024:
            raise ValueError("Invalid session")
        claims = jwt.decode(access, self._session_key, algorithms=["HS256"], audience=_AUDIENCE,
                            options={"require": ["sub", "iat", "exp", "aud"], "strict_aud": True})
        return UUID(claims["sub"])
