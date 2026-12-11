import json
import os
from uuid import uuid4

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from app.core.database import connect_database
from app.image_processing.core import encode_png
from app.image_processing.lighting import LightingRender
from app.miniapp_web import create_app, serve_miniapp
from app.repositories import media, projects
from app.services import lighting_previews as cache
from app.services.project_media import ProjectMedia
from test_lighting import _glint, _rgb, _tilt, _wall
from test_miniapp import API, TOKEN, _login, _png, launch_data, miniapp_database


def test_lighting_previews_authorize_inputs_and_publish_exact_bytes(miniapp_database, monkeypatch):
    clock = [0.]
    monkeypatch.setattr(cache, "monotonic", lambda: clock[0])
    pigment, shade = _wall()
    diffuse = pigment * shade
    primary = Image.fromarray(_rgb(diffuse + _glint(273, 171)))
    reference = _tilt((diffuse + _glint(328, 220)) * 1.12)
    with TestClient(create_app(miniapp_database, TOKEN)) as client:
        owner, stranger = _login(client, 101), _login(client, 202)

        def project(auth):
            assert client.post(API + "/consent", headers=auth).status_code == 204
            return client.post(API + "/projects", headers=auth, json={"name": "Wall"}).json()["id"]

        def upload(project_id, auth, image):
            response = client.post(f"{API}/projects/{project_id}/photos?upload_id={uuid4()}",
                                   headers=auth | {"Content-Type": "image/png"}, content=encode_png(image))
            assert response.status_code == 201, response.text
            return response.json()

        project_id = project(owner)
        main = upload(project_id, owner, primary)
        other = upload(project_id, owner, reference)
        third = upload(project_id, owner, Image.new("RGB", primary.size, "white"))
        duplicate = upload(project_id, owner, primary)
        cross_project = upload(project(owner), owner, reference)
        cross_owner = upload(project(stranger), stranger, reference)
        assert main["image_id"] != other["image_id"]
        url = f"{API}/photos/{main['id']}"
        rotated = client.post(url + "/revise", headers=owner, json={"rotation": 90}).json()
        assert rotated["image_id"] == main["image_id"]
        mask = client.post(url + f"/mask?draft_id={uuid4()}", headers=owner | {"Content-Type": "image/png"},
                           content=_png("L", size=primary.size, mask=255))
        assert mask.status_code == 201, mask.text
        paint = {"surface_id": mask.json()["id"], "version": 1, "hex": "#97A88C"}
        mode = {"lighting": "views", "reference_ids": [other["id"], third["id"]]}
        capabilities = client.get(API + "/workspace", headers=owner).json()
        assert capabilities["light_views"] is True and capabilities["light_model"] is False
        assert client.post(url + "/preview", headers=owner, json=paint | {"lighting": "iid"}).status_code == 503
        assert client.post(url + "/preview", headers=owner, json=paint | {"lighting": "views"}).status_code == 422
        assert client.post(url + "/preview", headers=owner,
                           json=paint | mode | {"reference_ids": [other["id"]] * 3}).status_code == 422
        for photo in (main, rotated, duplicate):
            response = client.post(url + "/preview", headers=owner, json=paint | mode | {"reference_ids": [photo["id"]]})
            assert response.json() == {"code": "lighting_invalid_references"}
        for photo in (cross_project, cross_owner):
            assert client.post(url + "/preview", headers=owner,
                               json=paint | mode | {"reference_ids": [photo["id"]]}).status_code == 404
        bad = client.post(url + "/preview", headers=owner, json=paint | mode | {"reference_ids": [third["id"]]})
        assert bad.json() == {"code": "lighting_alignment_failed"}

        def preview(finish):
            payload = paint | mode | {"finish": finish}
            response = client.post(url + "/preview", headers=owner, json=payload)
            assert response.status_code == 200, response.text
            assert response.headers["x-lighting-mode"] == "views"
            assert response.headers["x-lighting-status"] == "reflections_detected"
            assert response.headers["x-lighting-references"] == "1"
            assert response.headers["cache-control"] == "no-store"
            return response.content, payload | {"preview_id": response.headers["x-lighting-preview"]}

        matte, stale = preview("matte")
        clock[0] = 301.
        assert client.post(url + "/variants", headers=owner, json=stale).json() == {"code": "lighting_preview_expired"}
        gloss, current = preview("gloss")
        assert matte != gloss
        assert client.post(url + "/variants", headers=stranger, json=current).status_code == 404
        assert client.post(url + "/variants", headers=owner, json=current | {"hex": "#345678"}).json() == {
            "code": "lighting_preview_changed",
        }
        assert client.get(url + "/variants", headers=owner).json()["items"] == []
        saved = client.post(url + "/variants", headers=owner, json=current)
        assert saved.status_code == 201, saved.text
        assert saved.json()["lighting"] == "views"
        assert client.post(url + "/variants", headers=owner, json=current).json() == saved.json()
        persisted = f"{API}/variants/{saved.json()['id']}/raster"
        assert client.get(persisted, headers=owner).content == gloss
        assert client.get(persisted, headers=stranger).status_code == 404
        assert preview("gloss")[0] == gloss
        with connect_database(miniapp_database) as db:
            configuration = db.execute("SELECT algorithm, target FROM public.visualization_results").fetchone()
            assert configuration["algorithm"] != "v5"
            assert configuration["target"]["reference_ids"] == [other["id"]]
        assert client.delete(f"{API}/photos/{other['id']}", headers=owner).status_code == 204
        assert client.post(url + "/variants", headers=owner, json=current).status_code == 404
        assert client.get(persisted, headers=owner).content == gloss
        default_preview = client.post(url + "/preview", headers=owner, json=paint)
        assert default_preview.status_code == 200 and "x-lighting-preview" not in default_preview.headers
        sim = paint | {"lighting": "simulation", "reference_ids": [third["id"]], "finish": "gloss"}
        assert client.post(url + "/preview", headers=owner, json=sim).status_code == 422
        sim["light_point"] = [200, 150]
        assert client.post(url + "/preview", headers=owner, json=sim | {"reference_ids": [cross_owner["id"]]}).status_code == 404
        simulated = client.post(url + "/preview", headers=owner, json=sim)
        assert simulated.status_code == 200 and simulated.headers["x-lighting-mode"] == "simulation"
        matte_sim = client.post(url + "/preview", headers=owner, json=sim | {"finish": "matte"})
        assert matte_sim.status_code == 200 and matte_sim.content != simulated.content
        shifted = client.post(url + "/preview", headers=owner, json=sim | {"light_point": [800, 150]})
        assert shifted.status_code == 200 and shifted.content != simulated.content
        save_sim = sim | {"preview_id": simulated.headers["x-lighting-preview"]}
        assert client.post(url + "/variants", headers=owner, json=save_sim | {"light_point": [800, 150]}).status_code == 409
        saved_sim = client.post(url + "/variants", headers=owner, json=save_sim)
        assert saved_sim.status_code == 201 and saved_sim.json()["lighting"] == "simulation"
        assert client.get(f"{API}/variants/{saved_sim.json()['id']}/raster", headers=owner).content == simulated.content
        manual = sim | {"reference_ids": [], "light_point": None, "glare": [630, 520, 120, 140]}
        frames = [client.post(url + "/preview", headers=owner, json=manual | {"finish": finish})
                  for finish in ("matte", "satin", "gloss")]
        assert all(frame.status_code == 200 for frame in frames)
        assert len({frame.content for frame in frames}) == 3
        assert client.post(url + "/preview", headers=owner, json=manual | {"glare": [630, 520, 0, 140]}).status_code == 422
        save_manual = manual | {"preview_id": frames[-1].headers["x-lighting-preview"]}
        assert client.post(url + "/variants", headers=owner, json=save_manual | {"glare": [630, 520, 120, 100]}).status_code == 409
        manual_variant = client.post(url + "/variants", headers=owner, json=save_manual)
        assert manual_variant.status_code == 201
        assert client.get(f"{API}/variants/{manual_variant.json()['id']}/raster", headers=owner).content == frames[-1].content


def test_local_model_releases_db_and_does_not_rerun_on_save(miniapp_database, monkeypatch):
    pigment, shade = _wall()
    shading = np.broadcast_to(shade, pigment.shape).copy()
    primary = Image.fromarray(_rgb(pigment * shading))
    calls = []
    delete = None

    class TestModel:
        available = True
        fingerprint = "test-maps-v1"

        def __init__(self, directory, *, device):
            pass

        def predict(self, image):
            calls.append(image.size)
            if delete is not None:
                delete()
            return pigment, shading, np.zeros_like(pigment)

    monkeypatch.setattr("app.miniapp_web.LocalLightModel", TestModel)
    config = miniapp_database.model_copy(update={"light_model_dir": miniapp_database.blob_root})
    with TestClient(create_app(config, TOKEN)) as client:
        auth = _login(client, 101)
        assert client.get(API + "/workspace", headers=auth).json()["light_model"] is True
        with connect_database(miniapp_database) as db:
            owner = projects.telegram_owner(db, 101)
            project_id = projects.create(db, owner, "Wall")["id"]
            service = ProjectMedia(db, config.blob_root, owner)
            row = service.upload_revision(project_id, encode_png(primary), "image/png", upload_id=uuid4())
            surface, _ = service.save_brush(row["id"], None, 0, _png("L", size=primary.size, mask=255), draft_id=uuid4())
        url = f"{API}/photos/{row['id']}"
        paint = {"surface_id": str(surface), "version": 1, "hex": "#97A88C", "lighting": "iid"}
        preview = client.post(url + "/preview", headers=auth, json=paint)
        assert preview.status_code == 200, preview.text
        assert preview.headers["x-lighting-status"] == "no_reflection_evidence"
        assert preview.headers["x-lighting-references"] == "0"
        save = paint | {"preview_id": preview.headers["x-lighting-preview"]}
        saved = client.post(url + "/variants", headers=auth, json=save)
        assert saved.status_code == 201 and saved.json()["lighting"] == "iid"
        assert client.get(f"{API}/variants/{saved.json()['id']}/raster", headers=auth).content == preview.content
        assert calls == [primary.size]

        # A repeated render of an already saved recipe must show the actual saved PNG.
        with monkeypatch.context() as context:
            context.setattr("app.miniapp_web.recolor_with_lighting", lambda *args, **kwargs: LightingRender(primary, (), "no_reflection_evidence", ()))
            assert client.post(url + "/preview", headers=auth, json=paint).content == preview.content

        mask_url = f"{url}/surfaces/{surface}/mask?expected_version=1"
        assert client.put(mask_url, headers=auth | {"Content-Type": "image/png"},
                          content=_png("L", size=primary.size, mask=255)).status_code == 200
        assert client.post(url + "/variants", headers=auth, json=save).json() == {"code": "mask_changed"}

        def remove_during_render():
            assert client.delete(f"{API}/projects/{project_id}", headers=auth).status_code == 204
            with connect_database(miniapp_database) as db:
                assert media.collect(db, miniapp_database.blob_root) > 0

        delete = remove_during_render
        deleted = client.post(url + "/preview", headers=auth, json=paint | {"version": 2})
        assert deleted.status_code == 404 and "x-lighting-preview" not in deleted.headers


@pytest.mark.skipif(not os.getenv("TEST_MINIAPP_BROWSER"), reason="requires a local Chromium test browser")
def test_browser_renders_and_saves_real_multiview_variants(miniapp_database):
    from playwright.sync_api import expect, sync_playwright

    pigment, shade = _wall()
    diffuse = pigment * shade
    images = (Image.fromarray(_rgb(diffuse + _glint(273, 171))), _tilt(diffuse + _glint(328, 220)))
    files = [{"name": f"wall-{i}.png", "mimeType": "image/png", "buffer": encode_png(frame)} for i, frame in enumerate(images)]
    with serve_miniapp(miniapp_database, TOKEN, port=0) as port, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 412, "height": 880}, has_touch=True, is_mobile=True)
        room = _png(size=(320, 240))
        converted = []

        def simulate_profile_rejection(route):
            request = route.request
            if request.method != "POST":
                return route.fallback()
            if request.post_data_buffer == room:
                converted.append(request.url)
                return route.fulfill(status=422, json={"code": "unsupported_profile"})
            if request.headers.get("content-type") == "image/jpeg":
                assert request.post_data_buffer.startswith(b"\xff\xd8")
                converted.append(request.url)
            return route.fallback()

        page.route("**/photos?upload_id=*", simulate_profile_rejection)
        init = json.dumps(launch_data())
        page.route("https://telegram.org/js/telegram-web-app.js", lambda route: route.fulfill(
            content_type="text/javascript", body=f"window.Telegram={{WebApp:{{initData:{init}}}}};",
        ))
        page.goto(f"http://127.0.0.1:{port}/miniapp/")
        page.locator("#consent-accept").tap()
        page.locator("#project-name").fill("Wall")
        page.locator("#project-create").tap()
        expect(page.locator("#project-title")).to_have_text("Wall")
        expect(page.locator("#photo-file-pick")).to_be_enabled()
        expect(page.locator("#photo-file")).to_be_hidden()
        page.locator("#photo-file").set_input_files(files[0])
        page.locator("#photo-views").set_input_files(files[1])
        page.locator("#photo-light").set_input_files({"name": "room.png", "mimeType": "image/png",
                                                       "buffer": room})
        for slot, filename in (("file", "wall-0.png"), ("views", "wall-1.png"), ("light", "room.png")):
            expect(page.locator(f"#photo-{slot}-list")).to_contain_text(filename)
            expect(page.locator(f"#photo-{slot}-list img")).to_be_visible()
        page.locator("#photo-upload").tap()
        expect(page.locator("#lighting-mode")).to_have_value("simulation")
        assert len(converted) == len(set(converted)) == 2
        page.locator("#tool-auto").tap()
        page.locator("#auto-mode").select_option("full")
        page.locator("#selection-run").tap()
        page.locator("#mask-save").tap()
        page.locator("#lighting-mode").select_option("views")
        frames = []
        for finish in ("matte", "gloss"):
            page.locator("#paint-finish").select_option(finish)
            with page.expect_response(lambda response: response.url.endswith("/preview")) as draft:
                page.locator("#preview-render").tap()
            assert draft.value.ok
            assert draft.value.headers["x-lighting-references"] == "1"
            expect(page.locator("#lighting-status")).to_contain_text("Есть признаки бликов")
            frames.append(draft.value.body())
            with page.expect_response(lambda response: response.url.endswith("/variants") and response.request.method == "POST") as save:
                page.locator("#preview-save").tap()
            assert save.value.status == 201 and save.value.json()["finish"] == finish
        assert frames[0] != frames[1]
        page.locator("#editor-variants").tap()
        expect(page.locator("#variants-list")).to_contain_text("Матовый · По ракурсам")
        expect(page.locator("#variants-list")).to_contain_text("Глянцевый · По ракурсам")
        page.locator("#editor-color").tap()
        page.locator("#lighting-mode").select_option("simulation")
        expect(page.locator("#light-photo option:checked")).to_have_text("room-sRGB.jpg")
        expect(page.locator("#preview-render")).to_be_disabled()
        page.locator("#light-map").tap()
        with page.expect_response(lambda response: response.url.endswith("/preview")) as draft:
            page.locator("#preview-render").tap()
        assert draft.value.ok and draft.value.headers["x-lighting-mode"] == "simulation"
        expect(page.locator("#lighting-status")).to_contain_text("Показан условный блик")
        browser.close()
