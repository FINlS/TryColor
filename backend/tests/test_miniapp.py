from hashlib import sha256
import hmac
from io import BytesIO
import json
import os
from time import time
from urllib.parse import urlencode
from uuid import UUID, uuid4

from alembic import command
from fastapi.testclient import TestClient
import jwt
from PIL import Image
from psycopg import sql
import pytest
from sqlalchemy.exc import IntegrityError

from app.core.config import DatabaseSettings, TelegramSettings
from app.core.database import connect_database, migration_config
from app.miniapp_auth import MiniAppAuth, public_miniapp_url
from app.miniapp_web import create_app
from app.repositories import projects
from app.services.project_media import ProjectMedia
from app.telegram_bot import TelegramError, run
from app.telegram_ui import TelegramUI

TOKEN = "123456789:colorreality-miniapp-test-only-not-a-live-token"
API = "/miniapp/api"


def launch_data(user=101, *, stamp=None, token=TOKEN, **fields):
    pairs = {"query_id": "example-test-session", "user": json.dumps({"id": user, "first_name": "Тест"}, ensure_ascii=False),
             "auth_date": str(int(time()) if stamp is None else stamp), "signature": "example-signed-field"} | fields
    canonical = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), sha256).digest()
    return urlencode(pairs | {"hash": hmac.new(secret, canonical.encode(), sha256).hexdigest()})


@pytest.mark.parametrize("bad_data", [
    lambda: launch_data().replace("101", "999", 1),
    lambda: launch_data(stamp=int(time()) - 301),
    lambda: launch_data(stamp=int(time()) + 120),
    lambda: launch_data(True),
    lambda: launch_data(-1),
    lambda: launch_data(2**52),
    lambda: launch_data() + "&auth_date=1",
    lambda: launch_data() + "&unverified=true",
    lambda: "user=%FF&hash=invalid",
    lambda: "x" * 9000,
])
def test_rejects_untrusted_launch_data(bad_data):
    with pytest.raises(ValueError):
        MiniAppAuth(TOKEN).telegram_user(bad_data().encode())


def test_session_is_bound_to_signing_bot_and_uses_opaque_owner():
    auth = MiniAppAuth(TOKEN)
    assert auth.telegram_user(launch_data(2**40 + 17).encode()) == 2**40 + 17
    owner = uuid4()
    access = auth.issue(owner)
    assert auth.owner(access) == owner
    assert "telegram_id" not in jwt.decode(access, options={"verify_signature": False})
    with pytest.raises(jwt.InvalidTokenError):
        MiniAppAuth("987654321:rotated-fake-token-for-tests").owner(access)


def test_expired_session_is_rejected(monkeypatch):
    monkeypatch.setattr("app.miniapp_auth.time", lambda: time() - 3601)
    auth = MiniAppAuth(TOKEN)
    with pytest.raises(jwt.ExpiredSignatureError):
        auth.owner(auth.issue(uuid4()))


def test_bot_launch_button_is_native_and_deep_link_contains_no_credential(tmp_path):
    settings = TelegramSettings(postgres_password="fixture", blob_root=tmp_path, mini_app_public_url="https://editor.example.test/")

    class TelegramRecorder:
        payload = None

        def call(self, method, payload):
            assert method == "sendMessage"
            self.payload = payload

    telegram = TelegramRecorder()
    ui = TelegramUI(settings, None)
    ui.menu(telegram, 101)
    button = telegram.payload["reply_markup"]["inline_keyboard"][0][0]
    assert button == {"text": "Открыть ColorReality", "web_app": {"url": "https://editor.example.test/miniapp/"}}
    revision, surface = uuid4(), uuid4()
    deep_link = ui._brush_rows(uuid4(), uuid4(), revision, surface)[0][0]
    assert deep_link[1:] == ("web_app", f"https://editor.example.test/miniapp/?photo={revision}&surface={surface}")


def test_bot_registers_miniapp_in_telegram_menu(tmp_path):
    settings = TelegramSettings(postgres_password="fixture", blob_root=tmp_path, mini_app_public_url="https://editor.example.test")
    calls = {}

    class TelegramRecorder:
        def call(self, method, payload):
            calls[method] = payload
            if method == "getMe":
                return {"username": "testbot"}
            if method == "getUpdates":
                raise TelegramError(409)
            return True

    with pytest.raises(TelegramError):
        run(TelegramRecorder(), settings)
    assert calls["setChatMenuButton"] == {"menu_button": {
        "type": "web_app", "text": "ColorReality", "web_app": {"url": "https://editor.example.test/miniapp/"},
    }}


@pytest.mark.parametrize("origin", ["http://editor.example.test", "https://user@editor.example.test", "https://editor.example.test/app",
                                   "https://editor.example.test/?arg=x", "https://editor.example.test/#fragment"])
def test_miniapp_requires_an_https_origin(tmp_path, origin):
    settings = TelegramSettings(postgres_password="fixture", blob_root=tmp_path, mini_app_public_url=origin)
    with pytest.raises(ValueError):
        public_miniapp_url(settings)


@pytest.fixture
def miniapp_database(monkeypatch, tmp_path):
    if os.getenv("TEST_POSTGRES_MIGRATIONS") != "1":
        pytest.skip("requires disposable PostgreSQL")
    dbname = f"colorreality_miniapp_{uuid4().hex}"
    with connect_database(DatabaseSettings()) as admin:
        admin.autocommit = True
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
        try:
            monkeypatch.setenv("POSTGRES_DB", dbname)
            command.upgrade(migration_config(), "head")
            yield TelegramSettings(blob_root=tmp_path, mini_app_public_url="https://editor.example.test", smart_mask_dir=None)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def _login(client, user):
    response = client.post(API + "/session", content=launch_data(user), headers={"Content-Type": "text/plain;charset=UTF-8"})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _png(mode="RGB", size=(120, 80), *, mask=None):
    image = Image.new(mode, size, "tan" if mask is None else mask)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_migration_preserves_existing_chat_uploads_and_refuses_lossy_rollback(miniapp_database):
    original = _png()
    with connect_database(miniapp_database) as db:
        owner = projects.telegram_owner(db, 101, create_if_missing=True)
        project_id = projects.create(db, owner, "Старый проект")["id"]
        chat = ProjectMedia(db, miniapp_database.blob_root, owner).upload(project_id, 501, original, "image/png")

    # A database with only chat uploads can still run the previous schema.
    command.downgrade(migration_config(), "0007_image_white_balance")
    with connect_database(miniapp_database) as db:
        assert db.execute("SELECT telegram_message_id FROM public.project_images").fetchone()["telegram_message_id"] == 501
    command.upgrade(migration_config(), "head")
    with connect_database(miniapp_database) as db:
        service = ProjectMedia(db, miniapp_database.blob_root, owner)
        assert service.original(chat.resource_id).data == original
        assert service.brush_asset(chat.resource_id, None, 0, "photo") == chat.data
        miniapp = service.upload_revision(project_id, original, "image/png", upload_id=uuid4())

    with pytest.raises(IntegrityError):
        command.downgrade(migration_config(), "0007_image_white_balance")
    with connect_database(miniapp_database) as db:
        service = ProjectMedia(db, miniapp_database.blob_root, owner)
        assert service.original(miniapp["id"]).data == service.original(chat.resource_id).data == original


def test_shared_photo_workflow_and_owner_boundaries(miniapp_database):
    photo_with_glint = Image.new("RGB", (120, 80), "tan")
    photo_with_glint.paste((246, 242, 239), (15, 57, 19, 61))
    output = BytesIO()
    photo_with_glint.save(output, format="PNG")
    original = output.getvalue()
    with connect_database(miniapp_database) as db:
        owner = projects.telegram_owner(db, 101, create_if_missing=True)
        project = projects.create(db, owner, "Проект из чата")
        chat_photo = ProjectMedia(db, miniapp_database.blob_root, owner).upload(project["id"], 501, original, "image/png")

    with TestClient(create_app(miniapp_database, TOKEN)) as client:
        auth = _login(client, 101)
        other = _login(client, 202)
        project_path = f"{API}/projects/{project['id']}"
        assert client.get(API + "/projects").status_code == 401
        assert client.get(API + "/projects", headers=auth).json()["items"][0]["name"] == "Проект из чата"
        assert client.get(API + "/projects", headers=other).json()["items"] == []
        assert client.get(project_path, headers=other).status_code == 404
        assert client.delete(project_path, headers=other).status_code == 404
        assert client.get(f"{API}/photos/{chat_photo.resource_id}/raster", headers=auth).content == chat_photo.data
        assert client.get(f"{API}/photos/{chat_photo.resource_id}/original", headers=other).status_code == 404
        assert client.get(API + "/workspace", headers=auth).json()["consent"] is False
        assert client.patch(project_path, headers=auth, json={"name": "Гостиная"}).json()["name"] == "Гостиная"

        endpoint = project_path + f"/photos?upload_id={uuid4()}"
        image_auth = auth | {"Content-Type": "image/png"}
        assert client.post(endpoint, headers=image_auth, content=original).json() == {"code": "consent_required"}
        assert client.post(API + "/consent", headers=auth).status_code == 204
        assert client.post(endpoint, headers=image_auth, content=original).json()["version"] == 1
        response = client.post(endpoint, headers=image_auth, content=original)
        photo = response.json()
        assert response.status_code == 201 and photo["width"] == 120 and photo["height"] == 80
        assert client.post(endpoint, headers=image_auth, content=original).json()["id"] == photo["id"]
        assert len(client.get(project_path + "/photos", headers=auth).json()["items"]) == 2
        assert client.post(endpoint, headers=other | {"Content-Type": "image/png"}, content=original).status_code == 404
        assert client.post(endpoint, headers=image_auth | {"Content-Length": str(21 * 1024**2)}, content=original).status_code == 413
        bad_profile = BytesIO()
        photo_with_glint.save(bad_profile, format="JPEG", icc_profile=b"invalid ICC profile")
        rejected = client.post(project_path + f"/photos?upload_id={uuid4()}",
                               headers=auth | {"Content-Type": "image/jpeg"}, content=bad_profile.getvalue())
        assert rejected.status_code == 422 and rejected.json() == {"code": "unsupported_profile"}

        path = API + "/photos/" + photo["id"]
        assert client.get(path, headers=auth).json() == photo
        assert client.get(path + "/original", headers=auth).content == original
        for resource in (path, path + "/raster", path + "/surfaces", path + "/variants"):
            assert client.get(resource, headers=other).status_code == 404
        rotated = client.post(path + "/revise", headers=auth, json={"rotation": 90}).json()
        assert (rotated["width"], rotated["height"], rotated["version"]) == (80, 120, 2)
        picked = client.post(path + "/selection", headers=auth, json={"mode": "edges", "points": [{"x": 20, "y": 20, "label": 1}]})
        assert picked.status_code == 200
        assert client.post(path + "/selection", headers=auth, json={"mode": "smart", "points": [{"x": 20, "y": 20, "label": 1}]}).json() == {"code": "smart_unavailable"}
        assert client.post(path + "/selection", headers=auth, json={"mode": "edges", "points": [{"x": 20, "y": 20, "label": 0}]}).status_code == 422

        mask = _png("L", mask=255)
        new_mask = path + f"/mask?draft_id={uuid4()}"
        assert client.post(new_mask, headers=image_auth, content=_png("L", mask=0)).json() == {"code": "empty_mask"}
        saved = client.post(new_mask, headers=image_auth, content=mask)
        assert saved.status_code == 201
        surface = saved.json()["id"]
        assert client.post(new_mask, headers=image_auth, content=mask).json() == {"code": "mask_changed"}
        mask_path = f"{path}/surfaces/{surface}/mask"
        info_path = f"{path}/surfaces/{surface}"
        assert client.get(info_path, headers=auth).json() == {"id": surface, "version": 1}
        assert client.get(info_path, headers=other).status_code == 404
        assert client.get(f"{API}/photos/{rotated['id']}/surfaces/{surface}", headers=auth).status_code == 404
        assert client.get(mask_path + "?version=1", headers=auth).status_code == 200
        assert client.get(mask_path + "?version=1", headers=other).status_code == 404
        assert client.put(mask_path + "?expected_version=1", headers=image_auth, content=mask).json()["version"] == 2
        assert client.put(mask_path + "?expected_version=1", headers=image_auth, content=mask).status_code == 409
        assert client.post(f"{path}/surfaces/{surface}/restore", headers=auth, json={"version": 1, "expected_version": 2}).json()["version"] == 3

        selection = {"surface_id": surface, "version": 3}
        estimate = client.post(path + "/estimate", headers=auth, json=selection).json()
        balance = {"red": 115, "blue": 90}
        assert client.put(path + "/white-balance", headers=other, json=balance).status_code == 404
        assert client.put(path + "/white-balance", headers=auth, json=balance).json() == balance
        adjusted = client.post(path + "/estimate", headers=auth, json=selection).json()
        assert adjusted["hex"] != estimate["hex"] and adjusted["sample_count"] > 0
        eyedropper = client.post(path + "/estimate", headers=auth, json={"point": [60, 40]}).json()
        assert eyedropper["hex"] == adjusted["hex"] and eyedropper["sample_count"] > 0
        paint = selection | {"hex": "#97A88C"}
        assert client.post(f"{API}/photos/{rotated['id']}/preview", headers=auth, json=paint).status_code == 404
        draft = client.post(path + "/preview", headers=auth, json=paint)
        assert draft.status_code == 200 and draft.content != client.get(path + "/raster", headers=auth).content
        assert client.get(path + "/variants", headers=auth).json()["items"] == []
        variant = client.post(path + "/variants", headers=auth, json=paint).json()
        assert variant["finish"] == "matte"
        assert client.post(path + "/variants", headers=auth, json=paint | {"finish": "matte"}).json() == variant
        for endpoint in ("/preview", "/variants"):
            assert client.post(path + endpoint, headers=auth, json=paint | {"finish": "invalid"}).status_code == 422
        satin_paint = paint | {"finish": "satin"}
        satin_draft = client.post(path + "/preview", headers=auth, json=satin_paint)
        assert satin_draft.status_code == 200 and satin_draft.content != draft.content
        satin = client.post(path + "/variants", headers=auth, json=satin_paint).json()
        assert satin["finish"] == "satin" and satin["id"] != variant["id"]
        assert client.get(f"{API}/variants/{satin['id']}/raster", headers=auth).content == satin_draft.content
        assert {row["finish"] for row in client.get(path + "/variants", headers=auth).json()["items"]} == {"matte", "satin"}
        variant_path = f"{API}/variants/{variant['id']}"
        assert client.get(variant_path + "/raster", headers=auth).content == draft.content
        assert client.get(variant_path + "/raster", headers=other).status_code == 404
        assert client.delete(variant_path, headers=other).status_code == 404
        assert client.delete(variant_path, headers=auth).status_code == 204
        assert client.delete(path, headers=other).status_code == 404
        assert client.delete(path, headers=auth).status_code == 204
        assert client.get(f"{API}/photos/{rotated['id']}", headers=auth).status_code == 404
        assert client.get(f"{API}/photos/{chat_photo.resource_id}", headers=auth).status_code == 200


def test_favorites_catalog_and_strict_request_types(miniapp_database):
    with TestClient(create_app(miniapp_database, TOKEN)) as client:
        auth, other = _login(client, 101), _login(client, 202)
        assert client.post(API + "/session", json={"user_id": 101}).status_code == 415
        assert client.post(API + "/session", headers={"Content-Type": "text/plain"}, content="fake").status_code == 401
        assert client.post(API + "/projects", headers=auth, json={"name": "Нет", "owner": "ignored"}).status_code == 422
        assert client.get(API + "/projects?page=1001", headers=auth).status_code == 422
        item = client.post(API + "/favorites", headers=auth, json={"hex": "#97a88c"}).json()
        assert item["hex"] == "#97A88C"
        assert client.get(API + "/favorites", headers=other).json()["items"] == []
        assert client.delete(f"{API}/favorites/{item['id']}", headers=other).status_code == 404
        assert client.delete(f"{API}/favorites/{item['id']}", headers=auth).status_code == 204
        assert client.post(API + "/compare-colors", headers=auth, json={"first": "#97A88C", "second": "#97A88C"}).json() == {
            "delta_e00": 0.0, "delta_e76": 0.0,
        }
        demo = client.post(API + "/catalog", headers=auth, json={"hex": "#97A88C", "mode": "demo"}).json()
        assert demo["items"] and all("Демонстрационный" in row["name"] for row in demo["items"])
        assert client.post(API + "/catalog", headers=auth, json={"hex": "#97A88C", "mode": "official"}).json()["items"] == []


def test_detects_browser_launch_without_trusting_url_or_client_user(tmp_path):
    settings = TelegramSettings(postgres_password="fixture", blob_root=tmp_path)
    with TestClient(create_app(settings, TOKEN)) as client:
        redirect = client.get("/miniapp?photo=" + str(uuid4()), follow_redirects=False)
        assert redirect.headers["location"].startswith("/miniapp/?photo=")
        assert client.get("/miniapp/../openapi.json").status_code == 404
        response = client.get(API + "/workspace", headers={"X-Telegram-User": "101"})
        assert response.status_code == 401 and response.json() == {"code": "invalid_session"}


@pytest.mark.skipif(not os.getenv("TEST_MINIAPP_BROWSER"), reason="requires a local Chromium test browser")
def test_mobile_miniapp_loads_draws_paints_and_reopens(miniapp_database):
    from playwright.sync_api import expect, sync_playwright

    from app.miniapp_web import serve_miniapp

    with serve_miniapp(miniapp_database, TOKEN, port=0) as port, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 412, "height": 880}, has_touch=True, is_mobile=True)
        page = context.new_page()
        broken = []
        page.on("pageerror", lambda error: broken.append(str(error)))
        # The server verifies real-format signed launch data. Only Telegram's client bridge is simulated.
        init = json.dumps(launch_data())
        page.route("https://telegram.org/js/telegram-web-app.js", lambda route: route.fulfill(
            content_type="text/javascript", body=f"window.Telegram={{WebApp:{{initData:{init}, ready(){{}}, expand(){{}}}}}};",
        ))
        page.goto(f"http://127.0.0.1:{port}/miniapp/")
        page.locator("#consent-accept").tap()
        name = "Гостиная · тест"
        page.locator("#project-name").fill(name)
        page.locator("#project-create").tap()
        expect(page.locator("#project-title")).to_have_text(name)
        page.locator("#photo-file").set_input_files({"name": "room.png", "mimeType": "image/png", "buffer": _png()})
        with page.expect_response(lambda response: "upload_id=" in response.url and response.request.method == "POST") as upload:
            page.locator("#photo-upload").tap()
        revision = upload.value.json()["id"]
        canvas = page.locator("#mask-canvas")
        expect(canvas).to_be_visible()
        expect(canvas).to_have_attribute("width", "120")
        expect(canvas).to_have_attribute("height", "80")

        page.locator("#tool-auto").tap()
        page.locator("#auto-mode").select_option("full")
        page.locator("#selection-run").tap()
        expect(page.locator("#mask-state")).to_have_text("Не сохранено")
        page.locator("#mask-undo").tap()
        expect(page.locator("#mask-save")).to_be_disabled()

        touch = context.new_cdp_session(page)

        def stroke(start, end):
            canvas.scroll_into_view_if_needed()
            bounds = canvas.bounding_box()
            x, y, w, h = (bounds[key] for key in ("x", "y", "width", "height"))
            ax, ay = x + w * start[0], y + h * start[1]
            bx, by = x + w * end[0], y + h * end[1]
            touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": ax, "y": ay}]})
            touch.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": bx, "y": by}]})
            touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

        stroke((0.22, 0.5), (0.76, 0.5))
        expect(page.locator("#mask-save")).to_be_enabled()
        page.locator("#tool-eraser").tap()
        expect(page.locator("#tool-eraser")).to_have_attribute("aria-pressed", "true")
        stroke((0.68, 0.5), (0.69, 0.5))
        with page.expect_response(lambda response: "draft_id=" in response.url and response.request.method == "POST") as saved:
            page.locator("#mask-save").tap()
        surface = saved.value.json()["id"]
        expect(page.locator("#panel-color")).to_be_visible()

        variants = []
        page.locator('#palette [data-hex="#D5B996"]').tap()
        for finish in ("matte", "gloss"):
            page.locator("#paint-finish").select_option(finish)
            page.locator("#preview-render").tap()
            expect(page.locator("#preview-save")).to_be_enabled()
            if not variants:
                page.locator("#paint-finish").select_option("satin")
                expect(page.locator("#preview-save")).to_be_disabled()
                page.locator("#paint-finish").select_option("matte")
                page.locator("#preview-render").tap()
                page.locator("#view-original").tap()
                expect(page.locator("#stage-label")).to_have_text("Оригинал")
                page.locator("#view-original").tap()
            with page.expect_response(lambda response: response.url.endswith("/variants") and response.request.method == "POST") as paint:
                page.locator("#preview-save").tap()
            assert paint.value.json()["finish"] == finish
            variants.append(paint.value.json()["id"])
            expect(page.locator("#feedback-text")).to_contain_text("Вариант сохранён")

        # A new launch, without JS state, reopens the stored revision and both variants.
        page.goto(f"http://127.0.0.1:{port}/miniapp/?photo={revision}&surface={surface}")
        expect(page.locator("#editor-title")).to_be_visible()
        expect(page.locator(f"[data-surface-id='{surface}']")).to_have_attribute("aria-current", "true")
        page.locator("#tool-pick").tap()
        expect(page.locator("#tool-pick")).to_have_attribute("aria-pressed", "true")
        canvas.scroll_into_view_if_needed()
        box = canvas.bounding_box()
        page.touchscreen.tap(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        expect(page.locator("#point-estimate-result")).to_contain_text("Примерный цвет")
        page.locator("#editor-variants").tap()
        page.locator(f"[data-variant-id='{variants[0]}']").tap()
        expect(page.locator("#stage-label")).to_contain_text("#D5B996 · Матовый")
        page.locator("#compare-first").select_option(variants[0])
        page.locator("#compare-second").select_option(variants[1])
        page.locator("#compare-variants").tap()
        expect(page.locator("#comparison-range")).to_be_visible()
        expect(page.locator("#comparison-left")).to_have_text("#D5B996 · Матовый")
        expect(page.locator("#comparison-right")).to_have_text("#D5B996 · Глянцевый")

        page.locator("#photo-settings summary").tap()
        with page.expect_download() as queued:
            page.locator("#photo-download").tap()
        assert queued.value.suggested_filename == "ColorReality-original.png"
        assert queued.value.path().read_bytes() == _png()
        page.locator("#editor-mask").tap()
        page.locator("#mask-file").set_input_files({
            "name": "mask.png", "mimeType": "image/png", "buffer": _png("RGBA", mask=(0, 0, 0, 111)),
        })
        expect(page.locator("#feedback-text")).to_contain_text("Маска загружена для правки")
        with page.expect_response(lambda response: "expected_version=1" in response.url) as update_mask:
            page.locator("#mask-save").tap()
        assert update_mask.value.json() == {"id": surface, "version": 2}
        page.locator("#editor-mask").tap()
        page.locator("#surface-restore").tap()
        expect(page.locator("#mask-state")).to_have_text("Маска · версия 3")

        page.locator("#photo-crop").tap()
        canvas.scroll_into_view_if_needed()
        box = canvas.bounding_box()
        for edge in (0.25, 0.75):
            page.touchscreen.tap(box["x"] + box["width"] * edge, box["y"] + box["height"] * edge)
        with page.expect_response(lambda response: response.url.endswith("/revise") and response.request.method == "POST") as crop:
            page.locator("#crop-save").tap()
        assert crop.value.status == 201 and crop.value.json()["version"] == 2
        assert 58 <= crop.value.json()["width"] <= 62 and 38 <= crop.value.json()["height"] <= 42
        expect(page.locator("#editor-meta")).to_contain_text("Версия 2")
        assert not broken
        assert page.evaluate("[localStorage.length, sessionStorage.length]") == [0, 0]
        browser.close()

    with connect_database(miniapp_database) as db:
        owner = projects.telegram_owner(db, 101)
        data = ProjectMedia(db, miniapp_database.blob_root, owner).brush_asset(
            UUID(revision), UUID(surface), 3, "mask",
        )
    with Image.open(BytesIO(data)) as mask:
        assert mask.getpixel((39, 40)) == 255  # Drawn through a real touch sequence.
        assert mask.getpixel((82, 40)) == 0  # Erased through another touch sequence.
        assert mask.getpixel((0, 0)) == 0


@pytest.mark.skipif(not os.getenv("TEST_MINIAPP_BROWSER"), reason="requires a local Chromium test browser")
def test_mobile_miniapp_uploads_reference_batch_and_replays_expired_preview(miniapp_database):
    from playwright.sync_api import expect, sync_playwright

    from app.miniapp_web import serve_miniapp

    images = [_png(size=(120 + i, 80 + i)) for i in range(4)]
    files = [{"name": name, "mimeType": "image/png", "buffer": image}
             for name, image in zip(("left.png", "front.png", "right.png", "extra.png"), images)]
    attempts, upload_events, uploaded = [], [], {}
    previews, saves, variants = [], [], []
    capabilities = {"light_model": True}

    def route_upload(route):
        request = route.request
        if request.method != "POST":
            return route.fallback()
        index = images.index(request.post_data_buffer)
        key = request.url.split("upload_id=")[1]
        attempts.append((index, key))
        if (index == 2 and len(attempts) == 3) or index == 3:
            return route.fulfill(status=503, json={"code": "service_unavailable"})
        response = route.fetch()
        assert response.status == 201
        uploaded[index] = response.json()["id"]
        route.fulfill(response=response)

    def record_upload(phase, request):
        if request.method == "POST" and "upload_id=" in request.url:
            upload_events.append((phase, request.url.split("upload_id=")[1]))

    def route_workspace(route):
        response = route.fetch()
        route.fulfill(status=response.status, json=response.json() | capabilities)

    def route_preview(route):
        payload, preview_id = route.request.post_data_json, str(uuid4())
        previews.append((payload, preview_id))
        route.fulfill(content_type="image/png", body=images[1], headers={
            "X-Lighting-Preview": preview_id,
            "X-Lighting-Mode": payload["lighting"],
            "X-Lighting-References": str(min(1, len(payload["reference_ids"]))),
            "X-Lighting-Status": "reflections_detected" if saves and payload["lighting"] == "views" else "no_reflection_evidence",
        })

    def route_variants(route):
        if route.request.method == "GET":
            return route.fulfill(json={"items": variants, "more": False})
        payload = route.request.post_data_json
        saves.append(payload)
        if len(saves) == 1:
            return route.fulfill(status=409, json={"code": "lighting_preview_expired"})
        variants.append({key: payload[key] for key in ("hex", "finish", "lighting")} | {"id": str(uuid4())})
        route.fulfill(status=201, json=variants[-1])

    with serve_miniapp(miniapp_database, TOKEN, port=0) as port, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 412, "height": 880}, has_touch=True, is_mobile=True)
        broken = []
        page.on("pageerror", lambda error: broken.append(str(error)))
        page.on("request", lambda request: record_upload("start", request))
        page.on("response", lambda response: record_upload("response", response.request))
        init = json.dumps(launch_data())
        page.route("https://telegram.org/js/telegram-web-app.js", lambda route: route.fulfill(
            content_type="text/javascript", body=f"window.Telegram={{WebApp:{{initData:{init}}}}};",
        ))
        page.route("**/workspace", route_workspace)
        page.route("**/projects/*/photos**", route_upload)
        url = f"http://127.0.0.1:{port}/miniapp/"
        page.goto(url)
        page.locator("#consent-accept").tap()
        page.locator("#project-name").fill("Гостиная · разные ракурсы")
        with page.expect_response(lambda r: r.url.endswith(API + "/projects") and r.request.method == "POST") as created:
            page.locator("#project-create").tap()
        project_id = created.value.json()["id"]

        file_picker, upload = page.locator("#photo-file"), page.locator("#photo-upload")
        feedback = page.locator("#feedback-text")
        views_picker = page.locator("#photo-views")
        views_picker.set_input_files(files)
        expect(feedback).to_contain_text("до двух боковых ракурсов")
        expect(upload).to_be_disabled()
        assert not attempts
        file_picker.set_input_files(files[1])
        views_picker.set_input_files([files[0], files[2]])
        expect(page.locator("#photo-file-list li")).to_have_count(1)
        expect(page.locator("#photo-views-list li")).to_have_count(2)
        upload.tap()
        expect(page.locator("#upload-status-0")).to_have_text("Загружено")
        expect(page.locator("#upload-status-1")).to_have_text("Загружено")
        expect(page.locator("#upload-status-2")).to_contain_text("временно недоступен")
        expect(page.locator("#photo-continue")).to_be_enabled()
        expect(upload).to_have_text("Повторить загрузку")
        upload.tap()
        expect(page.locator("#editor-meta")).to_contain_text("121 × 81")
        assert [index for index, _ in attempts] == [1, 0, 2, 2]
        first_key, main_key, retry_key, retried = [key for _, key in attempts]
        assert retried == retry_key and len({UUID(key) for key in (first_key, main_key, retry_key)}) == 3
        assert upload_events == [(phase, key) for _, key in attempts for phase in ("start", "response")]

        main = uploaded[1]
        page.route(f"**/photos/{main}/preview", route_preview)
        page.route(f"**/photos/{main}/variants**", route_variants)
        page.locator("#tool-auto").tap()
        page.locator("#auto-mode").select_option("full")
        page.locator("#selection-run").tap()
        with page.expect_response(lambda r: "draft_id=" in r.url and r.request.method == "POST") as mask:
            page.locator("#mask-save").tap()
        surface = mask.value.json()["id"]
        mode = page.locator("#lighting-mode")
        first, second = page.locator("#reference-first"), page.locator("#reference-second")
        render, save, status = [page.locator(f"#{id}") for id in ("preview-render", "preview-save", "lighting-status")]
        expect(mode).to_have_value("views")
        expect(first).to_have_value(uploaded[0])
        expect(second).to_have_value(uploaded[2])
        render.tap()
        expect(status).to_contain_text("Учтено ракурсов: 1 из 2")
        expect(status).to_contain_text("предпросмотры одинаковы")
        expect(save).to_be_enabled()
        assert previews[-1][0] == {"surface_id": surface, "version": 1, "hex": "#97A88C", "finish": "matte",
                                   "lighting": "views", "reference_ids": [uploaded[0], uploaded[2]]}
        save.tap()
        expect(feedback).to_contain_text("Предпросмотр устарел")
        expect(save).to_be_disabled()
        expect(status).to_be_hidden()
        render.tap()
        expect(status).to_contain_text("Есть признаки бликов")
        expect(save).to_be_enabled()
        first.select_option("")
        expect(save).to_be_disabled()
        expect(status).to_be_hidden()
        render.tap()
        expect(save).to_be_enabled()
        assert previews[-1][0]["reference_ids"] == [uploaded[2]]
        save.tap()
        expect(feedback).to_contain_text("Вариант сохранён")
        assert saves == [payload | {"preview_id": preview_id} for payload, preview_id in (previews[0], previews[-1])]
        with page.expect_response(lambda r: "/variants?page=1" in r.url):
            page.locator("#editor-variants").tap()
        expect(page.locator("#variants-list")).to_contain_text("#97A88C · Матовый · По ракурсам")

        with connect_database(miniapp_database) as db:
            owner = projects.telegram_owner(db, 101)
            media = ProjectMedia(db, miniapp_database.blob_root, owner)
            same_photo = media.revise_revision(UUID(main), None, 90, relative=True)
            for i in range(8):
                media.upload_revision(UUID(project_id), _png(size=(90 + i, 80)), "image/png", upload_id=uuid4())

        page.goto(f"{url}?photo={main}&surface={surface}")
        page.locator("#editor-color").tap()
        expect(mode).to_have_value("standard")
        mode.select_option("views")
        expect(render).to_be_disabled()
        more = page.locator("#references-more")
        with page.expect_response(lambda r: r.url.endswith("/photos?page=1")):
            more.tap()
        expect(first.locator(f'option[value="{same_photo["id"]}"]')).to_have_count(0)
        first.select_option(uploaded[2])
        with page.expect_response(lambda r: r.url.endswith("/photos?page=2")):
            more.tap()
        expect(first).to_have_value(uploaded[2])
        first.select_option(uploaded[0])
        expect(second.locator(f'option[value="{uploaded[0]}"]')).to_have_count(0)
        second.select_option(uploaded[2])
        mode.select_option("iid")
        first.select_option("")
        second.select_option("")
        expect(render).to_be_enabled()
        render.tap()
        expect(status).to_contain_text("Учтено ракурсов: 0")
        assert previews[-1][0]["lighting"] == "iid" and previews[-1][0]["reference_ids"] == []
        expect(save).to_be_enabled()
        mode.select_option("standard")
        expect(save).to_be_disabled()
        expect(status).to_be_hidden()

        page.locator("#back-button").tap()
        file_picker.set_input_files(files[3])
        views_picker.set_input_files(files[0])
        upload.tap()
        expect(page.locator("#upload-status-0")).to_contain_text("временно недоступен")
        expect(page.locator("#upload-status-1")).to_have_text("Готово к загрузке")
        onward = page.locator("#photo-continue")
        expect(onward).to_be_disabled()
        file_picker.set_input_files(files[1])
        upload.tap()
        expect(page.locator("#editor-meta")).to_contain_text("121 × 81")
        expect(mode).to_have_value("views")

        capabilities.update(light_model=False, light_views=False)
        page.goto(f"{url}?photo={main}&surface={surface}")
        page.locator("#editor-color").tap()
        expect(mode).to_have_value("standard")
        expect(mode).to_be_disabled()
        expect(render).to_be_enabled()
        assert not broken
        assert page.evaluate("[localStorage.length, sessionStorage.length]") == [0, 0]
        browser.close()
