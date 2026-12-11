"""Owner-scoped editor and Telegram Mini App static assets, on a private listener."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import socket
from threading import BoundedSemaphore, Thread
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
import jwt
from psycopg import Error as DatabaseError
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
import uvicorn

from app import miniapp_models as form
from app.color_science.conversion import resolve_color, srgb_to_hex
from app.color_science.difference import delta_e00, delta_e76
from app.core.config import TelegramSettings
from app.core.database import connect_database
from app.image_processing.core import ImageProcessingError, encode_png
from app.image_processing.light_model import LocalLightModel
from app.image_processing.lighting import recolor_with_lighting, simulate_finish
from app.image_processing.raster import MAX_IMAGE_BYTES, MAX_MASK_BYTES
from app.image_processing.smart_mask import SmartSegmenter
from app.miniapp_auth import INIT_DATA_LIMIT, MiniAppAuth, public_miniapp_url
from app.palette import DEMO_NAMES, PALETTE
from app.repositories import media, projects
from app.services.catalog import match_catalogs
from app.services.lighting_previews import LightingPreview, LightingPreviewCache, LightingRecipe, open_work_png, recipe_fingerprint
from app.services.project_media import BrushConflict, ProjectMedia
from app.services.telegram_favorites import save_favorite
from app.services.telegram_projects import project_name

_ASSETS = Path(__file__).with_name("miniapp_assets")
_PAGE_SIZE = 10
_PHOTO_TYPES = {"image/jpeg", "image/png", "image/heic", "image/heif", "application/octet-stream"}
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; script-src 'self' https://telegram.org/js/telegram-web-app.js; "
    "style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors https://web.telegram.org; "
    "base-uri 'none'; form-action 'none'",
}
Page = Annotated[int, Query(ge=1, le=1000)]
VersionQuery = Annotated[int, Query(ge=1, lt=2**31 - 1)]


class MiniAppError(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code


def _content_type(request: Request) -> str:
    return request.headers.get("content-type", "").partition(";")[0].strip().lower()


async def _body(request: Request, limit: int, *, disconnect_code: str = "invalid_input") -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None:
        # Reject oversized bodies before buffering, and check the stream independently.
        if not declared.isascii() or not declared.isdecimal() or len(declared) > 10:
            raise MiniAppError(400, "invalid_input")
        if int(declared) > limit:
            raise MiniAppError(413, "too_large")
    data = bytearray()
    try:
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise MiniAppError(413, "too_large")
            data.extend(chunk)
    except ClientDisconnect:
        raise MiniAppError(400, disconnect_code) from None
    return bytes(data)


def _json(model):
    async def parse(request: Request):
        if _content_type(request) != "application/json":
            raise MiniAppError(415, "unsupported_media")
        body = await _body(request, 8192)
        try:
            return model.model_validate_json(body)
        except ValidationError:
            raise MiniAppError(422, "invalid_input") from None

    return Depends(parse)


def _required(row):
    if row is None:
        raise media.ResourceNotFound("Resource not found")
    return row


def _page(rows, page):
    return {"items": rows[:_PAGE_SIZE], "more": page < 1000 and len(rows) > _PAGE_SIZE}


def _photo(row, project_id=None):
    return {key: row[key] for key in ("id", "image_id", "width", "height", "version", "warnings")} | {
        "project_id": project_id if project_id is not None else row["project_id"],
        "white_balance": {"red": row["wb_red"], "blue": row["wb_blue"]},
    }


def _consent(db, owner):
    row = db.execute("SELECT telegram_media_consent FROM public.user_settings WHERE user_id = %s", (owner,)).fetchone()
    return bool(row and row["telegram_media_consent"])


def _png(data):
    return Response(data, media_type="image/png")


@contextmanager
def _bounded(slots: BoundedSemaphore) -> Iterator[None]:
    if not slots.acquire(blocking=False):
        raise MiniAppError(429, "busy")
    try:
        yield
    finally:
        slots.release()


def create_app(settings: TelegramSettings, bot_token: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    router = APIRouter(prefix="/miniapp/api")
    auth = MiniAppAuth(bot_token)
    model = (SmartSegmenter(settings.smart_mask_dir, backend=settings.smart_mask_backend)
             if settings.smart_mask_dir is not None else None)
    light_model = (LocalLightModel(settings.light_model_dir, device=settings.light_model_device)
                   if settings.lighting_previews_enabled and settings.light_model_dir is not None else None)
    light_slot, light_previews = BoundedSemaphore(1), LightingPreviewCache()
    work_slots, model_slot = BoundedSemaphore(2), BoundedSemaphore(1)

    def failure(status, code):
        headers = dict(_HEADERS)
        if status in (429, 503):
            headers["Retry-After"] = "3"
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return JSONResponse({"code": code}, status, headers)

    @app.middleware("http")
    async def secure_response(request, call_next):
        response = await call_next(request)
        response.headers.update(_HEADERS)
        return response

    @app.exception_handler(MiniAppError)
    async def app_error(request, error):
        return failure(error.status, error.code)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid_input(request, error):
        return failure(422, "invalid_input")

    @app.exception_handler(media.ResourceNotFound)
    async def not_found(request, error):
        return failure(404, "not_found")

    @app.exception_handler(BrushConflict)
    async def mask_conflict(request, error):
        return failure(409, "mask_changed")

    @app.exception_handler(media.MediaError)
    async def media_failure(request, error):
        return failure(409, "storage_unavailable")

    @app.exception_handler(ImageProcessingError)
    async def image_error(request, error):
        if error.code in {"smart_unavailable", "lighting_unavailable"}:
            return failure(503, error.code)
        if error.code in {"lighting_preview_expired", "lighting_preview_changed"}:
            return failure(409, error.code)
        if error.code == "image_too_large":
            return failure(413, "too_large")
        if error.code in {"unsupported_image_type", "mime_mismatch"}:
            return failure(415, "unsupported_media")
        if error.code in {"smart_empty", "insufficient_samples", "empty_mask", "image_sequence", "unsupported_bit_depth",
                           "unsupported_profile", "unsupported_hdr",
                           "lighting_alignment_failed", "lighting_reconstruction_failed", "lighting_invalid_references",
                          "invalid_image", "invalid_mask", "mask_size_mismatch", "image_dimensions_exceeded", "transparent_image"}:
            return failure(422, error.code)
        return failure(422, "invalid_input")

    @app.exception_handler(DatabaseError)
    @app.exception_handler(OSError)
    async def unavailable(request, error):
        return failure(503, "service_unavailable")

    def current_owner(request: Request) -> UUID:
        access = request.headers.get("authorization", "")
        if not access.startswith("Bearer "):
            raise MiniAppError(401, "invalid_session")
        try:
            return auth.owner(access[7:])
        except (ValueError, jwt.InvalidTokenError):
            raise MiniAppError(401, "invalid_session") from None

    # No postponed annotations: this dependency alias is local to the app factory.
    Owner = Annotated[UUID, Depends(current_owner)]

    @contextmanager
    def workspace(owner):
        with connect_database(settings) as db:
            yield ProjectMedia(db, settings.blob_root, owner)

    @app.get("/miniapp")
    def canonical(request: Request):
        return RedirectResponse("/miniapp/" + ("?" + request.url.query if request.url.query else ""))

    @app.get("/miniapp/")
    def index():
        return FileResponse(_ASSETS / "index.html")

    @app.get("/miniapp/{asset}")
    def static_asset(asset: str):
        types = {"ui.css": "text/css", "ui.js": "text/javascript", "mask-canvas.js": "text/javascript"}
        if asset not in types:
            raise MiniAppError(404, "not_found")
        return FileResponse(_ASSETS / asset, media_type=types[asset])

    def exchange(telegram_id):
        with connect_database(settings) as db:
            return auth.issue(projects.telegram_owner(db, telegram_id, create_if_missing=True))

    @router.post("/session")
    async def session(request: Request):
        if _content_type(request) != "text/plain":
            raise MiniAppError(415, "unsupported_media")
        raw = await _body(request, INIT_DATA_LIMIT)
        try:
            telegram_id = auth.telegram_user(raw)
        except (ValueError, RecursionError):
            raise MiniAppError(401, "invalid_session") from None
        return {"access_token": await run_in_threadpool(exchange, telegram_id)}

    @router.get("/workspace")
    def workspace_info(owner: Owner):
        with connect_database(settings) as db:
            return {"consent": _consent(db, owner), "smart_mask": model is not None,
                    "light_views": settings.lighting_previews_enabled, "light_model": light_model is not None and light_model.available,
                    "palette": [{"name": name, "hex": value} for name, value in PALETTE]}

    @router.post("/consent", status_code=204)
    def consent(owner: Owner):
        with connect_database(settings) as db:
            db.execute("UPDATE public.user_settings SET telegram_media_consent = true WHERE user_id = %s", (owner,))

    @router.get("/projects")
    def list_projects(owner: Owner, page: Page = 1):
        with connect_database(settings) as db:
            return _page(projects.list_projects(db, owner, _PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE), page)

    @router.post("/projects", status_code=201)
    def create_project(owner: Owner, payload: form.ProjectName = _json(form.ProjectName)):
        name = project_name(payload.name)
        with connect_database(settings) as db:
            return projects.create(db, owner, name)

    @router.get("/projects/{project_id}")
    def project(owner: Owner, project_id: UUID):
        with connect_database(settings) as db:
            return _required(projects.get(db, owner, project_id))

    @router.patch("/projects/{project_id}")
    def rename(owner: Owner, project_id: UUID, payload: form.ProjectName = _json(form.ProjectName)):
        with connect_database(settings) as db:
            return _required(projects.rename(db, owner, project_id, project_name(payload.name)))

    @router.delete("/projects/{project_id}", status_code=204)
    def delete_project(owner: Owner, project_id: UUID):
        with connect_database(settings) as db:
            if not projects.delete(db, owner, project_id):
                raise MiniAppError(404, "not_found")

    @router.get("/projects/{project_id}/photos")
    def photos(owner: Owner, project_id: UUID, page: Page = 1):
        with workspace(owner) as service:
            return _page(service.image_rows(project_id, page), page)

    def check_upload(owner, project_id):
        with connect_database(settings) as db:
            _required(projects.get(db, owner, project_id))
            if not _consent(db, owner):
                raise MiniAppError(403, "consent_required")

    def upload_photo(owner, project_id, upload_id, mime, data):
        with workspace(owner) as service:
            return _photo(service.upload_revision(project_id, data, mime, upload_id=upload_id), project_id)

    @router.post("/projects/{project_id}/photos", status_code=201)
    async def upload(request: Request, owner: Owner, project_id: UUID, upload_id: UUID):
        mime = _content_type(request)
        if mime not in _PHOTO_TYPES:
            raise MiniAppError(415, "unsupported_media")
        with _bounded(work_slots):
            await run_in_threadpool(check_upload, owner, project_id)
            data = await _body(request, MAX_IMAGE_BYTES, disconnect_code="upload_interrupted")
            return await run_in_threadpool(upload_photo, owner, project_id, upload_id, mime, data)

    @router.get("/photos/{revision}")
    def photo(owner: Owner, revision: UUID):
        with connect_database(settings) as db:
            return _photo(_required(media.revision(db, owner, revision)))

    @router.get("/photos/{revision}/raster")
    def raster(owner: Owner, revision: UUID):
        with workspace(owner) as service:
            return _png(service.brush_asset(revision, None, 0, "photo"))

    @router.get("/photos/{revision}/original")
    def original(owner: Owner, revision: UUID):
        with workspace(owner) as service:
            asset = service.original(revision)
        suffix = {"image/jpeg": "jpg", "image/png": "png", "image/heic": "heic", "image/heif": "heif"}[asset.mime]
        return Response(asset.data, media_type=asset.mime,
                        headers={"Content-Disposition": f'attachment; filename="colorreality-original.{suffix}"'})

    @router.post("/photos/{revision}/revise", status_code=201)
    def revise(owner: Owner, revision: UUID, payload: form.RevisionEdit = _json(form.RevisionEdit)):
        with _bounded(work_slots), workspace(owner) as service:
            parent = _required(media.revision(service.db, owner, revision))
            return _photo(service.revise_revision(revision, payload.crop, payload.rotation, relative=True), parent["project_id"])

    @router.delete("/photos/{revision}", status_code=204)
    def delete_photo(owner: Owner, revision: UUID):
        with workspace(owner) as service:
            service.delete_image(revision)

    @router.get("/photos/{revision}/surfaces")
    def surfaces(owner: Owner, revision: UUID, page: Page = 1):
        with workspace(owner) as service:
            return _page(service.surface_rows(revision, page), page)

    @router.get("/photos/{revision}/surfaces/{surface}")
    def surface_info(owner: Owner, revision: UUID, surface: UUID):
        with workspace(owner) as service:
            row = service.surface_mask(revision, surface)
            return {"id": row["surface_id"], "version": row["version"]}

    @router.get("/photos/{revision}/surfaces/{surface}/mask")
    def mask(owner: Owner, revision: UUID, surface: UUID, version: VersionQuery):
        with workspace(owner) as service:
            row = service.surface_mask(revision, surface, version)
            return _png(service.store.read(row["raster_id"]).data)

    def save_mask(owner, revision, surface, version, data, draft):
        with workspace(owner) as service:
            identifier, next_version = service.save_brush(revision, surface, version, data, draft_id=draft)
            return {"id": identifier, "version": next_version}

    async def receive_mask(request, owner, revision, surface, version, draft=None):
        if _content_type(request) != "image/png":
            raise MiniAppError(415, "unsupported_media")
        with _bounded(work_slots):
            data = await _body(request, MAX_MASK_BYTES)
            return await run_in_threadpool(save_mask, owner, revision, surface, version, data, draft)

    @router.post("/photos/{revision}/mask", status_code=201)
    async def new_mask(request: Request, owner: Owner, revision: UUID, draft_id: UUID):
        return await receive_mask(request, owner, revision, None, 0, draft_id)

    @router.put("/photos/{revision}/surfaces/{surface}/mask")
    async def update_mask(request: Request, owner: Owner, revision: UUID, surface: UUID, expected_version: VersionQuery):
        return await receive_mask(request, owner, revision, surface, expected_version)

    @router.post("/photos/{revision}/surfaces/{surface}/restore")
    def restore(owner: Owner, revision: UUID, surface: UUID, payload: form.MaskRestore = _json(form.MaskRestore)):
        if payload.version >= payload.expected_version:
            raise MiniAppError(422, "invalid_input")
        with _bounded(work_slots), workspace(owner) as service:
            service.surface_mask(revision, surface, payload.version)
            service.restore_mask(surface, payload.expected_version, payload.version)
            return {"id": surface, "version": payload.expected_version + 1}

    @router.post("/photos/{revision}/selection")
    def select(owner: Owner, revision: UUID, payload: form.Selection = _json(form.Selection)):
        if payload.mode == "smart" and model is None:
            raise MiniAppError(503, "smart_unavailable")
        hints = tuple((p.x, p.y, p.label) for p in payload.points)
        with _bounded(model_slot if payload.mode == "smart" else work_slots), workspace(owner) as service:
            return _png(service.selection_png(revision, hints, segmenter=model if payload.mode == "smart" else None,
                                              fill_small_holes=payload.fill_small_holes))

    @router.put("/photos/{revision}/white-balance")
    def white_balance(owner: Owner, revision: UUID, payload: form.WhiteBalance = _json(form.WhiteBalance)):
        with workspace(owner) as service:
            service.set_white_balance(revision, payload.red, payload.blue)
        return payload

    def estimate_area(service, revision, surface, version, point=None):
        red, blue = service.white_balance(revision)
        balance = (red / 100, blue / 100)
        if point is not None:
            return service.eyedropper(revision, point, balance)
        service.surface_mask(revision, surface, version)
        return service.analyze(surface, version, balance)

    @router.post("/photos/{revision}/estimate")
    def estimate(owner: Owner, revision: UUID, payload: form.Estimate = _json(form.Estimate)):
        with _bounded(work_slots), workspace(owner) as service:
            result = estimate_area(service, revision, payload.surface_id, payload.version, payload.point)
        return {"hex": srgb_to_hex(result.srgb), "lab": result.lab, "sample_count": result.sample_count}

    def enhanced_recipe(revision, payload, target):
        analyzer = light_model if payload.lighting == "iid" else None
        if not settings.lighting_previews_enabled or (payload.lighting == "iid" and (analyzer is None or not analyzer.available)):
            raise MiniAppError(503, "lighting_unavailable")
        return LightingRecipe(revision, payload.surface_id, payload.version, target.hex, payload.finish, payload.lighting,
                              tuple(sorted(payload.reference_ids)), recipe_fingerprint(analyzer), payload.light_point, payload.glare), analyzer

    def lighting_preview(owner, revision, payload, target):
        recipe, analyzer = enhanced_recipe(revision, payload, target)
        args = revision, recipe.surface, recipe.version, recipe.references
        with _bounded(light_slot):
            # Do not hold database or collector locks while aligning photos or running inference.
            with workspace(owner) as service:
                inputs = service.lighting_inputs(*args)
                primary, mask, refs = service.lighting_snapshot(inputs)
            image, coverage = open_work_png(primary), open_work_png(mask)
            if recipe.mode == "simulation":
                result = simulate_finish(image, coverage, target.srgb, finish=recipe.finish,
                                         light_point=recipe.light_point, glare=recipe.glare)
            else:
                result = recolor_with_lighting(image, coverage, target.srgb, finish=recipe.finish,
                                               references=tuple(map(open_work_png, refs)), model=analyzer)
            accepted = tuple(recipe.references[index] for index in result.accepted)
            png, status, warnings = encode_png(result.image), result.status, result.warnings
            with workspace(owner) as service:
                if service.lighting_inputs(*args) != inputs:
                    raise MiniAppError(409, "lighting_preview_changed")
                _, _, saved = service.lighting_variant(inputs, target, recipe, accepted)
                if saved is not None:
                    png = service.store.read(saved["raster_id"]).data
                    status = "reflections_detected" if "reflections_detected" in saved["warnings"] else "no_reflection_evidence"
            preview_id = light_previews.put(LightingPreview(owner, recipe, inputs, accepted, status, warnings, png))
        return Response(png, media_type="image/png", headers={
            "X-Lighting-Preview": str(preview_id), "X-Lighting-Mode": recipe.mode,
            "X-Lighting-References": str(len(accepted)), "X-Lighting-Status": status,
        })

    @router.post("/photos/{revision}/preview")
    def preview(owner: Owner, revision: UUID, payload: form.Paint = _json(form.Paint)):
        target = resolve_color("hex", payload.hex)
        if payload.lighting != "standard":
            return lighting_preview(owner, revision, payload, target)
        with _bounded(work_slots), workspace(owner) as service:
            service.surface_mask(revision, payload.surface_id, payload.version)
            result = service.draft(payload.surface_id, payload.version, target, finish=payload.finish)
            return _png(encode_png(result.image))

    @router.get("/photos/{revision}/variants")
    def variants(owner: Owner, revision: UUID, page: Page = 1):
        with workspace(owner) as service:
            return _page(service.variant_rows(revision, page), page)

    @router.post("/photos/{revision}/variants", status_code=201)
    def save_variant(owner: Owner, revision: UUID, payload: form.PaintSave = _json(form.PaintSave)):
        target = resolve_color("hex", payload.hex)
        with _bounded(work_slots), workspace(owner) as service:
            if payload.lighting == "standard":
                service.surface_mask(revision, payload.surface_id, payload.version)
                row = service.save_variant(payload.surface_id, payload.version, target, finish=payload.finish)
            else:
                recipe, _ = enhanced_recipe(revision, payload, target)
                inputs = service.lighting_inputs(revision, recipe.surface, recipe.version, recipe.references, publish=True)
                preview = light_previews.get(payload.preview_id, owner)
                if preview is None:
                    raise MiniAppError(409, "lighting_preview_expired")
                if preview.recipe != recipe or preview.inputs != inputs:
                    raise MiniAppError(409, "lighting_preview_changed")
                row = service.publish_lighting(inputs, target, preview)
        return {"id": row["id"], "hex": row["target"]["hex"], "finish": row["target"]["finish"],
                "lighting": row["target"].get("lighting")}

    @router.get("/variants/{variant}/raster")
    def variant_raster(owner: Owner, variant: UUID):
        with workspace(owner) as service:
            return _png(service.view_variant(variant).data)

    @router.delete("/variants/{variant}", status_code=204)
    def delete_variant(owner: Owner, variant: UUID):
        with workspace(owner) as service:
            service.delete_variant(variant)

    @router.get("/favorites")
    def favorites(owner: Owner, page: Page = 1):
        with connect_database(settings) as db:
            rows = db.execute(
                """SELECT id, sample->>'hex' AS hex FROM public.telegram_color_favorites
                   WHERE owner_id = %s ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s""",
                (owner, _PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE),
            ).fetchall()
        return _page(rows, page)

    @router.post("/favorites", status_code=201)
    def favorite(owner: Owner, payload: form.Color = _json(form.Color)):
        color = resolve_color("hex", payload.hex)
        with connect_database(settings) as db:
            identifier = save_favorite(db, owner, color)
        if identifier is None:
            raise MiniAppError(409, "favorites_full")
        return {"id": identifier, "hex": color.hex}

    @router.delete("/favorites/{favorite_id}", status_code=204)
    def remove_favorite(owner: Owner, favorite_id: UUID):
        with connect_database(settings) as db:
            deleted = db.execute("DELETE FROM public.telegram_color_favorites WHERE id = %s AND owner_id = %s",
                                 (favorite_id, owner))
            if not deleted.rowcount:
                raise MiniAppError(404, "not_found")

    @router.post("/compare-colors")
    def compare(owner: Owner, payload: form.Compare = _json(form.Compare)):
        first, second = (resolve_color("hex", value).effective_lab for value in (payload.first, payload.second))
        return {"delta_e00": float(delta_e00(first, second)), "delta_e76": float(delta_e76(first, second))}

    @router.post("/catalog")
    def catalog(owner: Owner, payload: form.CatalogQuery = _json(form.CatalogQuery)):
        with _bounded(work_slots), workspace(owner) as service:
            if payload.photo is not None:
                photo = payload.photo
                lab = estimate_area(service, photo.revision_id, photo.surface_id, photo.version).lab
            else:
                lab = resolve_color("hex", payload.hex).effective_lab
            results = match_catalogs(service.db, lab)
        rows = getattr(results, payload.mode)
        return {"items": [{"name": DEMO_NAMES.get(row.name, row.name) if payload.mode == "demo" else row.name,
                           "code": row.code, "hex": row.hex, "delta_e00": row.delta_e00,
                           "manufacturer": row.manufacturer_name, "collection": row.catalog_name,
                           "source": row.source_uri, "version": row.catalog_version} for row in rows],
                "excluded": getattr(results, payload.mode + "_excluded")}

    app.include_router(router)
    return app


@contextmanager
def serve_miniapp(settings: TelegramSettings, bot_token: str, *, port: int | None = None):
    if public_miniapp_url(settings) is None:
        yield None
        return
    with socket.create_server(("127.0.0.1", settings.mini_app_port if port is None else port)) as sock:
        config = uvicorn.Config(create_app(settings, bot_token), lifespan="off", ws="none", access_log=False,
                                proxy_headers=False, timeout_graceful_shutdown=5)
        server = uvicorn.Server(config)
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            yield sock.getsockname()[1]
        finally:
            server.should_exit = True
            worker.join(timeout=7)
