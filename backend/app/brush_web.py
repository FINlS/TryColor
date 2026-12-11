from contextlib import contextmanager
from pathlib import Path
import socket
from threading import Thread

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
import jwt
import psycopg
from starlette.concurrency import run_in_threadpool
import uvicorn

from app.brush_links import brush_base, read_grant
from app.core.config import TelegramSettings
from app.core.database import connect_database
from app.image_processing.core import ImageProcessingError
from app.repositories.media import MediaError
from app.services.project_media import BrushConflict, ProjectMedia

_ASSETS = Path(__file__).with_name("brush_assets")
_LIMIT = 8 * 1024**2
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"}


def create_app(settings=None):
    settings = settings or TelegramSettings()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def failure(code, message):
        return JSONResponse({"code": message}, code, _HEADERS)

    def grant(request):
        auth = request.headers.get("authorization", "")
        return read_grant(settings, auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else "")

    @app.get("/brush")
    def editor():
        return FileResponse(_ASSETS / "index.html", headers=_HEADERS)

    @app.get("/brush/ui.js")
    def script():
        return FileResponse(_ASSETS / "ui.js", media_type="text/javascript", headers=_HEADERS)

    @app.get("/brush/ui.css")
    def stylesheet():
        return FileResponse(_ASSETS / "ui.css", headers=_HEADERS)

    @app.get("/brush/data/{kind}")
    def media_file(kind: str, request: Request):
        try:
            owner, revision, surface, version, _ = grant(request)
        except (ValueError, TypeError, AttributeError, jwt.InvalidTokenError):
            return failure(401, "expired")
        if kind not in {"photo", "mask"}:
            return failure(404, "missing")
        try:
            with connect_database(settings) as db:
                data = ProjectMedia(db, settings.blob_root, owner).brush_asset(revision, surface, version, kind)
        except BrushConflict:
            return failure(409, "changed")
        except MediaError:
            return failure(404, "missing")
        except (OSError, psycopg.Error):
            return failure(503, "unavailable")
        if data is None:
            return Response(status_code=204, headers=_HEADERS)
        return Response(data, media_type="image/png", headers=_HEADERS)

    def save(grant_values, body):
        owner, revision, surface, version, draft = grant_values
        with connect_database(settings) as db:
            ProjectMedia(db, settings.blob_root, owner).save_brush(revision, surface, version, body, draft_id=draft)

    @app.post("/brush/data/mask")
    async def store_mask(request: Request):
        try:
            values = grant(request)
        except (ValueError, TypeError, AttributeError, jwt.InvalidTokenError):
            return failure(401, "expired")
        if request.headers.get("content-type") != "image/png":
            return failure(415, "invalid_mask")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _LIMIT:
                return failure(413, "too_large")
            body.extend(chunk)
        try:
            await run_in_threadpool(save, values, bytes(body))
        except BrushConflict:
            return failure(409, "changed")
        except ImageProcessingError:
            return failure(422, "invalid_mask")
        except MediaError:
            return failure(409, "missing_or_full")
        except (OSError, psycopg.Error):
            return failure(503, "unavailable")
        return Response(status_code=204, headers=_HEADERS)

    return app


@contextmanager
def serve_brush(settings, port):
    if brush_base(settings) is None:
        yield
        return
    with socket.create_server(("127.0.0.1", port)) as sock:
        server = uvicorn.Server(uvicorn.Config(create_app(settings), lifespan="off", ws="none", access_log=False, proxy_headers=False))
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            yield sock.getsockname()[1]
        finally:
            server.should_exit = True
            worker.join(timeout=5)
