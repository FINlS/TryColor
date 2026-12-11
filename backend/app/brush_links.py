from pathlib import PurePosixPath
from time import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import jwt

_AUDIENCE = "colorreality-brush"


def brush_base(settings):
    if settings.brush_public_url is None and settings.brush_secret is None:
        return None
    if settings.brush_public_url is None or settings.brush_secret is None:
        raise ValueError("Set both BRUSH_PUBLIC_URL and BRUSH_SECRET.")
    base = settings.brush_public_url.rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment
            or ".." in PurePosixPath(url.path).parts):
        raise ValueError("BRUSH_PUBLIC_URL must be an HTTPS base URL.")
    return base


def brush_url(settings, owner, revision, surface=None, version=0):
    base = brush_base(settings)
    if base is None:
        return None
    token = jwt.encode({"aud": _AUDIENCE, "exp": int(time()) + 900, "owner": str(owner), "revision": str(revision),
                        "surface": str(surface) if surface is not None else "", "version": version, "draft": str(uuid4())},
                       settings.brush_secret.get_secret_value(), algorithm="HS256")
    return base + "/brush#" + token


def read_grant(settings, token):
    if settings.brush_secret is None or not 0 < len(token) <= 2048:
        raise ValueError("Missing brush grant")
    values = jwt.decode(token, settings.brush_secret.get_secret_value(), algorithms=["HS256"], audience=_AUDIENCE,
                        options={"require": ["exp", "aud", "owner", "revision", "surface", "version", "draft"]})
    version = values["version"]
    if type(version) is not int or not 0 <= version < 2**31 - 1 or (values["surface"] == "") != (version == 0):
        raise ValueError("Invalid brush grant")
    return (UUID(values["owner"]), UUID(values["revision"]), UUID(values["surface"]) if version else None,
            version, UUID(values["draft"]))
