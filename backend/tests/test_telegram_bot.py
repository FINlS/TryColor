from io import BytesIO
import json
import os
import struct
from uuid import UUID, uuid4
import zlib
from urllib.error import HTTPError

from alembic import command
from PIL import Image
from psycopg import sql
import pytest

from app import telegram_bot
from app.core.config import DatabaseSettings, TelegramSettings
from app.core.database import connect_database, migration_config
from app.repositories.media import collect
from app.telegram_ui import TelegramUI


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.files = {}
        self.downloads = []

    def call(self, method, payload, *, photo=None, document=None):
        self.calls.append((method, payload, photo if document is None else document))

    def download(self, file_id, limit):
        self.downloads.append((file_id, limit))
        return self.files[file_id]


def update(text, sender=101, *, chat_id=None, chat_type="private", is_bot=False):
    return {"message": {
        "chat": {"id": sender if chat_id is None else chat_id, "type": chat_type},
        "from": {"id": sender, "is_bot": is_bot}, "text": text,
    }}


def test_color_swatch_has_expected_srgb_pixels():
    reply = telegram_bot.reply_to("/compare #FF0000 #0000FF", "testbot")
    assert "Left: #FF0000\nRight: #0000FF" in reply.text
    assert "\u0394E00: 52.8782" in reply.text
    data = reply.image
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    width, height, depth, color = struct.unpack_from(">IIBB", data, 16)
    assert (width, height, depth, color) == (480, 160, 8, 2)
    assert data[37:42] == b"sRGB\0"
    length = struct.unpack_from(">I", data, 46)[0]
    row = b"\0" + b"\xff\0\0" * 240 + b"\0\0\xff" * 240
    assert zlib.decompress(data[54:54 + length]) == row * height


def test_color_commands_use_effective_color_and_reject_invalid_input():
    assert telegram_bot.reply_to("#808080", "testbot").text.startswith("#808080\nRGB (8-bit): 128 128 128")
    assert telegram_bot.reply_to("/color@testbot lab 60 130 90", "testbot").text.endswith("reduced chroma.")
    equal = telegram_bot.reply_to("/compare #FF0000 | rgb 255 0 0", "testbot")
    assert "\u0394E00: 0.0000\n\u0394E76: 0.0000" in equal.text
    for text in ("/color #fff", "/color rgb 256 0 0", "/color hsv nan 1 1", "/compare #FF0000"):
        reply = telegram_bot.reply_to(text, "testbot")
        assert reply.text.startswith("Invalid color") and reply.image is None


def test_only_matching_private_human_chats_receive_replies():
    bot = FakeTelegram()
    for incoming in (
        update("/newproject Bad", chat_type="group"), update("/newproject Bad", chat_id=102),
        update("/newproject Bad", is_bot=True), update("/newproject@otherbot Bad"),
        update("/newproject Bad", sender=-1), update("/start", sender=True), update(None),
    ):
        telegram_bot._handle_update(bot, incoming, "testbot", None)
    assert bot.calls == []
    telegram_bot._handle_update(bot, update("/start"), "testbot", None)
    method, payload, photo = bot.calls.pop()
    assert method == "sendMessage" and payload["chat_id"] == 101 and "/newproject" in payload["text"] and photo is None
    telegram_bot._handle_update(bot, update("/color #FFFFFF"), "testbot", None)
    method, payload, photo = bot.calls.pop()
    assert method == "sendPhoto" and payload["caption"].startswith("#FFFFFF") and photo is not None


def test_transport_reports_rate_limit_without_exposing_token(monkeypatch):
    bot = telegram_bot.Telegram("123456:fake-token-not-for-telegram")

    def rate_limited(request, *, timeout):
        raise HTTPError(request.full_url, 429, "Too Many Requests", None, BytesIO(
            b'{"ok":false,"error_code":429,"parameters":{"retry_after":4}}'
        ))

    monkeypatch.setattr(bot._opener, "open", rate_limited)
    with pytest.raises(telegram_bot.TelegramError) as raised:
        bot.call("getUpdates", {})
    assert (raised.value.code, raised.value.retry_after) == (429, 4)
    assert "fake-token" not in str(raised.value)


@pytest.mark.parametrize("body", [b"[]", b"invalid JSON", b'{"ok":true}'])
def test_transport_rejects_invalid_responses(monkeypatch, body):
    bot = telegram_bot.Telegram("123456:fake-token-not-for-telegram")
    monkeypatch.setattr(bot._opener, "open", lambda *_args, **_kwargs: BytesIO(body))
    with pytest.raises(telegram_bot.TelegramError):
        bot.call("getMe", {})


def test_upload_budget_bounds_senders_and_resets(monkeypatch):
    now = 0
    monkeypatch.setattr(telegram_bot, "monotonic", lambda: now)
    budget = telegram_bot.UploadBudget()
    for sender in range(1, 6):
        assert all(budget.take(sender) for _ in range(4))
        assert not budget.take(sender)
    assert not budget.take(6)
    now = 60
    assert budget.take(1) and budget.take(6)


def test_polling_recovers_without_replaying_handled_update(monkeypatch, capsys):
    failures = iter([telegram_bot.TelegramError(), [{"update_id": 7}], telegram_bot.TelegramError(429, 8),
                     [], telegram_bot.TelegramError(), telegram_bot.TelegramError(409)])
    offsets, sleeps, handled = [], [], []
    startup_attempts = 0

    class Bot:
        def call(self, method, payload):
            nonlocal startup_attempts
            if method == "getMe":
                startup_attempts += 1
                if startup_attempts == 1:
                    raise telegram_bot.TelegramError()
                return {"username": "testbot"}
            if method == "getUpdates":
                offsets.append(payload["offset"])
                result = next(failures)
                if isinstance(result, Exception):
                    raise result
                return result

    monkeypatch.setattr(telegram_bot, "sleep", sleeps.append)
    monkeypatch.setattr(telegram_bot, "_handle_update", lambda bot, update, *args: handled.append(update["update_id"]))
    with pytest.raises(telegram_bot.TelegramError) as result:
        telegram_bot.run(Bot(), None)
    assert result.value.code == 409
    assert handled == [7]
    assert offsets == [0, 0, 8, 8, 8, 8]
    assert sleeps == [3, 3, 8, 3]
    assert capsys.readouterr().out.count("Listening as @testbot") == 1


def test_start_diagnostics_distinguish_empty_poll_delivery_and_failure(monkeypatch, capsys):
    class Bot(FakeTelegram):
        polls = iter([
            [],
            [update("/start private-payload") | {"update_id": 1}],
            [update("Старт") | {"update_id": 2}],
            telegram_bot.TelegramError(409),
        ])
        sent = 0

        def call(self, method, payload, **kwargs):
            if method == "getMe":
                return {"username": "testbot"}
            if method == "getUpdates":
                result = next(self.polls)
                if isinstance(result, Exception):
                    raise result
                return result
            if method == "sendMessage":
                self.sent += 1
                if self.sent == 2:
                    raise telegram_bot.TelegramError(403, method="sendMessage")
            return super().call(method, payload, **kwargs)

    bot = Bot()
    with pytest.raises(telegram_bot.TelegramError) as raised:
        telegram_bot.run(bot, None, diagnostics=True)
    assert raised.value.code == 409
    output = capsys.readouterr()
    assert output.out.count("Telegram received: start.") == 2
    assert "Telegram start: response confirmed." in output.out
    assert "Telegram poll OK: no incoming updates." in output.out
    assert "Telegram sendMessage failed (code=403)." in output.err
    assert "private-payload" not in output.out + output.err
    payload = next(payload for method, payload, _ in bot.calls if method == "sendMessage")
    assert "Мои проекты" in payload["reply_markup"]["inline_keyboard"][0][0]["text"]


@pytest.fixture
def database(monkeypatch, tmp_path):
    if os.getenv("TEST_POSTGRES_MIGRATIONS") != "1":
        pytest.skip("requires a local PostgreSQL test server")
    dbname = f"colorreality_bot_{uuid4().hex}"
    with connect_database(DatabaseSettings()) as admin:
        admin.autocommit = True
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
        try:
            monkeypatch.setenv("POSTGRES_DB", dbname)
            monkeypatch.delenv("AUTH_JWT_SECRET", raising=False)
            monkeypatch.delenv("BLOB_ROOT", raising=False)
            command.upgrade(migration_config(), "head")
            yield TelegramSettings(blob_root=tmp_path)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def send(database, sender, text):
    bot = FakeTelegram()
    telegram_bot._handle_update(bot, update(text, sender), "testbot", database)
    method, payload, photo = bot.calls.pop()
    assert method == "sendMessage" and payload["chat_id"] == sender and photo is None
    return payload["text"]


def test_project_lifecycle_uses_telegram_id_and_hides_foreign_projects(database):
    alice, bob = 2**40 + 101, 102
    assert send(database, bob, "/projects").startswith("No projects")
    with connect_database(database) as db:
        assert db.execute("SELECT count(*) AS n FROM public.users").fetchone()["n"] == 0

    created = send(database, alice, "/newproject Living Room")
    project_id = UUID(created.split("ID: ")[1])
    assert "Living Room" in send(database, alice, "/projects")
    assert "Living Room" in send(database, alice, f"/project {project_id}")
    assert "Renamed room" in send(database, alice, f"/renameproject {project_id} Renamed room")
    send(database, bob, "/newproject Other Room")
    assert "Other Room" not in send(database, alice, "/projects")
    assert "Renamed room" not in send(database, bob, "/projects")
    for text in (f"/project {project_id}", f"/renameproject {project_id} Stolen", f"/deleteproject {project_id} confirm"):
        assert send(database, bob, text) == "Project not found."

    assert "To confirm" in send(database, alice, f"/deleteproject {project_id}")
    assert "Renamed room" in send(database, alice, f"/project {project_id}")
    assert send(database, alice, f"/deleteproject {project_id} confirm") == "Project deleted."
    assert send(database, alice, f"/project {project_id}") == "Project not found."
    with connect_database(database) as db:
        rows = db.execute("SELECT telegram_user_id, email, password_hash FROM public.users ORDER BY telegram_user_id").fetchall()
    assert rows == [{"telegram_user_id": owner, "email": None, "password_hash": None} for owner in (bob, alice)]


def test_project_pagination_and_name_validation(database):
    for args in ("", "x" * 121, "Invalid\nname", "Invalid\0name"):
        assert send(database, 101, f"/newproject {args}").startswith("Invalid project")
    for n in range(11):
        send(database, 101, f"/newproject Room {n:02}")
    first, second = (send(database, 101, f"/projects {page}") for page in (1, 2))
    assert first.count("ID:") == 10 and "/projects 2" in first and "Room 00" not in first
    assert second.count("ID:") == 1 and "Room 00" in second


def test_telegram_photo_to_saved_recolor_and_catalog(database):
    project_id = UUID(send(database, 101, "/newproject Test room").split("ID: ")[1])
    bot = FakeTelegram()
    source = Image.new("RGB", (32, 20), (160, 120, 100))
    source.paste((30, 75, 125), (24, 0, 32, 20))
    file = BytesIO()
    source.save(file, format="PNG")
    original = file.getvalue()
    bot.files["wall"] = original

    def command(text, sender=101):
        telegram_bot._handle_update(bot, update(text, sender), "testbot", database)
        return bot.calls.pop()

    def upload(sender=101):
        incoming = update(None, sender)
        incoming["message"].update(
            caption=f"/upload {project_id}", message_id=301,
            document={"file_id": "wall", "file_size": len(original), "mime_type": "image/png"},
        )
        telegram_bot._handle_update(bot, incoming, "testbot", database)
        return bot.calls.pop()

    assert "/mediaaccept" in upload()[1]["text"]
    assert not bot.downloads
    assert upload(102)[1]["text"] == "Resource not found."
    assert not bot.downloads
    assert command("/mediaaccept")[1]["text"].startswith("Uploads enabled.")
    method, uploaded, data = upload()
    assert method == "sendDocument" and data.mime == "image/png"
    revision = UUID(uploaded["caption"].splitlines()[0].split(": ")[1])
    assert upload()[1] == uploaded
    assert command(f"/images {project_id}")[1]["text"].count(str(revision)) == 1
    assert command(f"/original {revision}")[2].data == original
    assert command(f"/photo {revision}", 102)[1]["text"] == "Resource not found."

    crop = command(f"/crop {revision} 0 0 24 20 90")
    assert crop[0] == "sendDocument" and "20 × 24" in crop[1]["caption"]
    assert "Preview only" in command(f"/mask {revision} 10 10")[1]["caption"]
    assert "camera" not in command(f"/analyze {uuid4()} 1")[1]["text"].lower()
    saved = command(f"/mask {revision} 10 10 5 save")
    surface = UUID(saved[1]["caption"].splitlines()[0].split(": ")[1])
    assert "#A07864" in command(f"/analyze {surface} 1")[1]["text"]
    assert "#A07864" in command(f"/pick {revision} 10 10")[1]["text"]
    assert "Mask version: 2" in command(f"/brush {surface} 1 erase 10 10 2")[1]["caption"]
    assert "Latest version: 2" in command(f"/brush {surface} 1 add 10 10 2")[1]["text"]
    assert f"{surface} | mask v2" in command(f"/surfaces {revision}")[1]["text"]
    assert "Mask version: 1" in command(f"/showmask {surface} 1")[1]["caption"]
    assert "Mask version: 3" in command(f"/restoremask {surface} 2 1")[1]["caption"]
    painted = command(f"/paint {surface} 1 #A7C1A9")
    variant_id = UUID(painted[1]["caption"].splitlines()[0].split(": ")[1])
    assert command(f"/paint {surface} 1 #A7C1A9")[1] == painted[1]
    with Image.open(BytesIO(painted[2].data)) as result:
        assert result.getpixel((0, 0)) != source.getpixel((0, 0))
        assert result.getpixel((31, 19)) == source.getpixel((31, 19))
    assert command(f"/variant {variant_id} before")[2].data == data.data
    assert str(variant_id) in command(f"/variants {revision}")[1]["text"]
    other = command(f"/paint {surface} 1 #223355")
    other_id = UUID(other[1]["caption"].splitlines()[0].split(": ")[1])
    comparison = command(f"/comparevariants {variant_id} {other_id}")
    assert "Left: #A7C1A9\nRight: #223355" in comparison[1]["caption"]
    with Image.open(BytesIO(comparison[2].data)) as result:
        assert result.size == (72, 20)
    assert command(f"/comparevariants {variant_id} {other_id}", 102)[1]["text"] == "Resource not found."
    assert "DEMO (synthetic" in command(f"/matchphoto {surface} 1 demo")[1]["text"]
    assert "No compatible published" in command("/match #A7C1A9")[1]["text"]
    assert "DEMO (synthetic" in command("/match demo #A7C1A9")[1]["text"]
    assert command(f"/deletephoto {revision}")[1]["text"].endswith("confirm")
    assert command(f"/deletephoto {revision} confirm")[1]["text"].startswith("Photo and its revisions")
    assert command(f"/variant {variant_id}")[1]["text"] == "Resource not found."
    with connect_database(database) as db:
        assert collect(db, database.blob_root) >= 6
    assert not list(database.blob_root.iterdir())


def test_recolor_versions_keep_saved_variants_and_cache_v5_separately(database):
    from hashlib import sha256

    from psycopg.types.json import Jsonb

    from app.color_science.conversion import resolve_color
    from app.image_processing.core import encode_png, recolor
    from app.services.project_media import ProjectMedia

    project = UUID(send(database, 101, "/newproject Recolor versions").split("ID: ")[1])
    source = Image.linear_gradient("L").resize((48, 48)).convert("RGB")
    target = resolve_color("hex", "#FFFFFF")
    with connect_database(database) as db:
        owner = db.execute("SELECT id FROM public.users WHERE telegram_user_id = 101").fetchone()["id"]
        service = ProjectMedia(db, database.blob_root, owner)
        revision = service.upload(project, 301, encode_png(source), "image/png").resource_id
        surface = service.suggest_mask(revision, 0, 0, 12, save=True, mode="full").resource_id
        mask_id = db.execute("SELECT id FROM public.surface_masks WHERE surface_id = %s", (surface,)).fetchone()["id"]

        # Use distinct stored PNGs for old versions without keeping their renderers.
        historical = recolor(source, Image.new("L", source.size, 255), target.srgb)
        legacy_renders = {
            "v1": (encode_png(historical.image), list(historical.warnings)),
            "v2": (encode_png(Image.new("RGB", source.size, (220, 220, 220))), []),
            "v3": (encode_png(Image.new("RGB", source.size, (236, 236, 236))), []),
            "v4": (encode_png(Image.new("RGB", source.size, (242, 242, 242))), []),
        }
        value = {"hex": target.hex, "srgb": target.srgb, "lab": target.effective_lab, "profile": target.profile,
                 "requested_space": target.requested_space, "requested_value": target.requested_value,
                 "in_srgb_gamut": target.in_srgb_gamut, "source": "digital_input"}
        target_key = sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        legacy = {}
        for algorithm, (png, warnings) in legacy_renders.items():
            key = service.store.write(png, "image/png")
            variant_id = db.execute(
                """INSERT INTO public.visualization_results (mask_id, raster_id, algorithm, target, warnings, target_key)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                (mask_id, key, algorithm, Jsonb(value), Jsonb(warnings), target_key),
            ).fetchone()["id"]
            legacy[variant_id] = png

        draft = service.draft(surface, 1, target)
        assert db.execute("SELECT algorithm FROM public.visualization_results ORDER BY algorithm").fetchall() == [
            {"algorithm": "v1"}, {"algorithm": "v2"}, {"algorithm": "v3"}, {"algorithm": "v4"},
        ]
        current = service.paint(surface, 1, target)
        assert current.resource_id not in legacy
        assert current.data == encode_png(draft.image) and current.data not in legacy.values()
        assert service.paint(surface, 1, target) == current
        for variant_id, png in legacy.items():
            assert service.view_variant(variant_id).data == png
        assert db.execute(
            "SELECT algorithm FROM public.visualization_results WHERE target_key = %s ORDER BY algorithm", (target_key,),
        ).fetchall() == [{"algorithm": "v1"}, {"algorithm": "v2"}, {"algorithm": "v3"}, {"algorithm": "v4"}]
        assert db.execute(
            "SELECT algorithm, target->>'finish' AS finish FROM public.visualization_results WHERE id = %s",
            (current.resource_id,),
        ).fetchone() == {"algorithm": "v5", "finish": "matte"}


def test_favorites_are_idempotent_and_private(database):
    result = send(database, 101, "/favorite #aa8844")
    identifier = UUID(result.split("ID: ")[1])
    assert send(database, 101, "/favorite #AA8844") == result
    assert send(database, 101, "/favorites").count(str(identifier)) == 1
    assert send(database, 102, f"/unfavorite {identifier}") == "Favorite not found."
    assert send(database, 101, f"/unfavorite {identifier}") == "Favorite removed."


def test_button_markup_is_json_in_photo_multipart(monkeypatch):
    bot = telegram_bot.Telegram("123456:fake-token-not-for-telegram")
    markup = {"inline_keyboard": [[{"text": "До", "callback_data": "cr:test"}]]}

    def open_request(request, *, timeout):
        body = request.data.split(b'name="reply_markup"\r\n\r\n', 1)[1].split(b"\r\n", 1)[0]
        assert json.loads(body) == markup
        return BytesIO(b'{"ok":true,"result":{}}')

    monkeypatch.setattr(bot._opener, "open", open_request)
    bot.call("sendPhoto", {"chat_id": 101, "reply_markup": markup}, photo=b"photo")


def test_russian_button_flow_saves_and_reopens_variant(database):
    bot = FakeTelegram()
    ui = TelegramUI(database, telegram_bot.UploadBudget())
    sender = 101

    def receive(incoming):
        before = len(bot.calls)
        telegram_bot._handle_update(bot, incoming, "testbot", database, ui=ui)
        assert len(bot.calls) > before
        return bot.calls[-1][1]

    def text(value):
        return receive(update(value, sender))

    def find(prefix):
        screen = next(payload for method, payload, _ in reversed(bot.calls) if method in {"sendMessage", "sendPhoto", "sendDocument"})
        keyboard = screen["reply_markup"]["inline_keyboard"]
        matches = [button["callback_data"] for row in keyboard for button in row if button["text"].startswith(prefix)]
        assert len(matches) == 1, (prefix, keyboard)
        return matches[0]

    def press(code):
        assert len(code.encode()) <= 64
        return receive({"callback_query": {
            "id": "callback", "data": code, "from": {"id": sender},
            "message": {"chat": {"type": "private", "id": sender}},
        }})

    def tap(label):
        return press(find(label))

    def count(table):
        with connect_database(database) as db:
            return db.execute(sql.SQL("SELECT count(*) AS n FROM public.{}").format(sql.Identifier(table))).fetchone()["n"]

    text("/start")
    tap("Сравнить цвета")
    tap("Шалфей")
    assert "ΔE00: 0.00" in tap("Шалфей")["caption"]
    tap("В меню")
    tap("Палитра")
    tap("Шалфей")
    assert "Нет опубликованных" in tap("Подобрать близкие цвета")["text"]
    demo = tap("Показать демо")["text"]
    assert "не реальные краски" in demo and "Synthetic" not in demo
    tap("В меню")
    tap("Палитра")
    tap("Шалфей")
    tap("В избранное")
    tap("К палитре")
    tap("Избранное")
    tap("Шалфей")
    tap("В меню")
    tap("Создать проект")
    assert text("Гостиная")["text"] == "Проект: Гостиная"
    tap("Добавить фото")
    assert not bot.downloads
    tap("Согласен")
    source = Image.new("RGB", (80, 60), (160, 120, 100))
    source.paste((50, 40, 190), (60, 0, 80, 60))
    file = BytesIO()
    source.save(file, format="PNG")
    bot.files["img"] = file.getvalue()
    incoming = update(None, sender)
    incoming["message"].update(message_id=102, document={"file_id": "img", "mime_type": "image/png"})
    assert receive(incoming)["caption"].startswith("Фото сохранено")
    tap("Выделить поверхность")
    assert tap("Вся область")["caption"].startswith("Выбрано всё фото")
    assert count("surface_masks") == 0
    tap("Сохранить выделение")
    with connect_database(database) as db:
        blob_id = db.execute("SELECT raster_id FROM public.surface_masks").fetchone()["raster_id"]
    with Image.open(database.blob_root / f"{blob_id}.blob") as mask:
        assert mask.getextrema() == (255, 255)
    tap("Убрать участок")
    tap("A1")
    tap("Вся клетка")
    with connect_database(database) as db:
        blob_id = db.execute("SELECT raster_id FROM public.surface_masks WHERE version = 2").fetchone()["raster_id"]
    with Image.open(database.blob_root / f"{blob_id}.blob") as mask:
        assert mask.getpixel((0, 0)) == 0 and mask.getpixel((26, 0)) == 255
    tap("К фото")
    tap("Выделить поверхность")
    tap("B2")
    assert "Выделено" in tap("Подбор по цвету")["caption"]
    tap("Учитывать границы")
    tap("Уточнить область")
    tap("B2")
    assert count("surface_masks") == 2
    tap("Сохранить выделение")
    tap("Убрать участок")
    tap("B2")
    tap("Малая")
    assert count("surface_masks") == 4
    tap("Вернуть предыдущую")
    initial = tap("Оценить цвет по фото")
    assert "красный 100%" in initial["caption"]
    neutral = bot.calls[-1][2]
    tap("Баланс белого")
    assert "красный 110%" in tap("Красный +")["caption"]
    with connect_database(database) as db:
        assert db.execute("SELECT wb_red FROM public.image_revisions").fetchone()["wb_red"] == 100
    assert "красный 110%" in tap("Применить")["caption"]
    assert bot.calls[-1][2] != neutral
    tap("К поверхности")
    tap("Выбрать цвет")
    tap("Избранное")
    tap("Шалфей")
    tap("Примерить на фото")
    tap("До")
    tap("После")
    assert count("visualization_results") == 0
    save = find("Сохранить вариант")
    assert press(save)["caption"].startswith("Вариант сохранён")
    assert press(save)["text"].startswith("Эта кнопка устарела")
    assert count("visualization_results") == 1
    tap("К вариантам")
    tap("К фото")
    tap("Поверхности")
    tap("Поверхность 1")
    tap("Выбрать цвет")
    tap("Песочный")
    tap("Сохранить вариант")
    tap("Сравнить с другим")
    assert tap("Шалфей")["caption"].startswith("Сравнение двух сохранённых вариантов")
    assert count("visualization_results") == 2

    # After a process restart, old buttons expire, but saved resources are unchanged.
    ui = TelegramUI(database, telegram_bot.UploadBudget())
    press(save)
    tap("Мои проекты")
    tap("Гостиная")
    tap("Мои фото")
    tap("Фото ·")
    tap("Обрезать фото")
    tap("A1")
    assert tap("B2")["caption"].startswith("Фото обрезано")
    assert count("image_revisions") == 2
    tap("К проекту")
    tap("Мои фото")
    keyboard = bot.calls[-1][1]["reply_markup"]["inline_keyboard"]
    original = next(button for row in keyboard for button in row if "80×60" in button["text"])
    press(original["callback_data"])
    tap("Поверхности")
    tap("Поверхность 1")
    assert "красный 110%" in tap("Оценить цвет по фото")["caption"]
    tap("К поверхности")
    tap("К фото")
    tap("Варианты")
    result = tap("Шалфей")
    assert result["caption"].startswith("Сохранённый вариант")
    tap("Удалить вариант")
    tap("Да, удалить")
    assert count("visualization_results") == 1

    sender = 201
    text("/start")
    assert tap("Мои проекты")["text"] == "Здесь пока нет проектов."


def test_smart_mask_buttons_refine_save_and_offer_fallback(database):
    from app.image_processing.core import ImageProcessingError
    from app.services.project_media import ProjectMedia
    from app.repositories import projects

    user = 101
    bot = FakeTelegram()
    ui = TelegramUI(database, telegram_bot.UploadBudget())

    class Segmenter:
        calls = []
        unavailable = False

        def predict(self, image, key, hints, *, fill_small_holes=False):
            self.calls.append((key, hints))
            if self.unavailable:
                raise ImageProcessingError("smart_unavailable", "Missing model")
            mask = Image.new("L", image.size, 0)
            mask.paste(255, (0, 0, image.width // 2, image.height))
            return mask

    segmenter = ui.segmenter = Segmenter()
    source = BytesIO()
    Image.new("RGB", (90, 60), "tan").save(source, format="PNG")
    with connect_database(database) as db:
        owner = projects.telegram_owner(db, user, create_if_missing=True)
        project = projects.create(db, owner, "Стена")["id"]
        revision = ProjectMedia(db, database.blob_root, owner).upload(project, 17, source.getvalue(), "image/png").resource_id

    def tap(label):
        keyboard = bot.calls[-1][1]["reply_markup"]["inline_keyboard"]
        button = next(b for row in keyboard for b in row if b["text"] == label)
        update = {"callback_query": {"id": "cb", "data": button["callback_data"], "from": {"id": user},
                                    "message": {"chat": {"type": "private", "id": user}}}}
        assert telegram_bot._handle_update(bot, update, "testbot", database, ui=ui)
        return bot.calls[-1][1]

    ui.dispatch(bot, user, ("photo", project, revision))
    tap("Умное выделение")
    tap("B1")
    tap("Уточнить точку")
    tap("B2")
    assert "50.0%" in tap("Использовать центр клетки")["caption"]
    tap("Это лишнее")
    tap("B3")
    assert "Подсказок: 2" in tap("Использовать центр клетки")["caption"]
    with connect_database(database) as db:
        assert db.execute("SELECT count(*) AS n FROM public.surface_masks").fetchone()["n"] == 0
    assert "Выделение сохранено" in tap("Сохранить выделение")["caption"]
    assert [label for _, _, label in segmenter.calls[-1][1]] == [1, 0]
    assert all(key[0] == owner for key, _ in segmenter.calls)
    with connect_database(database) as db:
        assert db.execute("SELECT count(*) AS n FROM public.surface_masks").fetchone()["n"] == 1
    segmenter.unavailable = True
    tap("К фото")
    tap("Умное выделение")
    tap("B1")
    assert "недоступно" in tap("Использовать центр клетки")["text"]
    assert "Нажмите клетку" in tap("Обычное выделение")["caption"]


@pytest.fixture
def brush_case(database):
    from app.core.config import TelegramSettings
    from app.repositories import projects
    from app.services.project_media import ProjectMedia

    settings = TelegramSettings(**(database.model_dump() | {
        "brush_public_url": "https://editor.example.test", "brush_secret": "brush-signing-fixture-not-for-deployment",
    }))
    source = BytesIO()
    Image.new("RGB", (120, 80), "tan").save(source, format="PNG")
    with connect_database(settings) as db:
        owner = projects.telegram_owner(db, 101, create_if_missing=True)
        outsider = projects.telegram_owner(db, 202, create_if_missing=True)
        project = projects.create(db, owner, "Brush")["id"]
        revision = ProjectMedia(db, settings.blob_root, owner).upload(project, 17, source.getvalue(), "image/png").resource_id
    return settings, owner, outsider, project, revision


def test_brush_link_scopes_access_and_rejects_stale_writes(brush_case):
    from fastapi.testclient import TestClient

    from app.brush_links import brush_url, read_grant
    from app.brush_web import create_app

    settings, owner, outsider, project, revision = brush_case
    bot = FakeTelegram()
    TelegramUI(settings, telegram_bot.UploadBudget()).dispatch(bot, 101, ("photo", project, revision))
    markup = bot.calls[-1][1]["reply_markup"]["inline_keyboard"]
    button = next(b for row in markup for b in row if b["text"] == "Рисовать по фото")
    token = button["url"].split("#")[1]
    assert read_grant(settings, token)[:4] == (owner, revision, None, 0)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "image/png"}
    other = brush_url(settings, outsider, revision).split("#")[1]
    mask = BytesIO()
    Image.new("RGBA", (120, 80), (255, 255, 255, 128)).save(mask, format="PNG")
    with TestClient(create_app(settings)) as client:
        response = client.get("/brush")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert client.get("/brush/data/photo").status_code == 401
        assert client.get("/brush/data/photo", headers={"Authorization": f"Bearer {other}"}).status_code == 404
        assert client.get("/brush/data/photo", headers=headers).headers["content-type"] == "image/png"
        assert client.get("/brush/data/mask", headers=headers).status_code == 204
        assert client.post("/brush/data/mask", headers=headers, content=b"not an image").status_code == 422
        assert client.post("/brush/data/mask", headers=headers, content=mask.getvalue()).status_code == 204
        assert client.post("/brush/data/mask", headers=headers, content=mask.getvalue()).status_code == 409
        surface = read_grant(settings, token)[4]
        updated = brush_url(settings, owner, revision, surface, 1).split("#")[1]
        patch = headers | {"Authorization": f"Bearer {updated}"}
        result = client.get("/brush/data/mask", headers=patch)
        with Image.open(BytesIO(result.content)) as image:
            assert image.mode == "L" and image.getextrema() == (128, 128)
        assert client.post("/brush/data/mask", headers=patch, content=mask.getvalue()).status_code == 204
        assert client.get("/brush/data/mask", headers=patch).status_code == 409


@pytest.mark.skipif(not os.getenv("TEST_BRUSH_BROWSER"), reason="requires optional local browser verification")
def test_browser_draw_erase_undo_and_save(brush_case):
    from playwright.sync_api import expect, sync_playwright

    from app.brush_links import brush_url, read_grant
    from app.brush_web import serve_brush

    settings, owner, _, _, revision = brush_case
    token = brush_url(settings, owner, revision).split("#")[1]
    with serve_brush(settings, 0) as port, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 430, "height": 850}, has_touch=True, is_mobile=True)
        page.goto(f"http://127.0.0.1:{port}/brush#{token}")
        expect(page.locator("#status")).to_have_text("Маска готова к правке.")
        bounds = page.locator("canvas").bounding_box()
        x, y, w, h = (bounds[name] for name in ("x", "y", "width", "height"))
        page.mouse.move(x + w * 0.2, y + h * 0.5)
        page.mouse.down()
        page.mouse.move(x + w * 0.8, y + h * 0.5, steps=12)
        page.mouse.up()
        page.locator("#erase").tap()
        page.touchscreen.tap(x + w * 0.5, y + h * 0.5)
        page.locator("#undo").tap()
        page.touchscreen.tap(x + w * 0.7, y + h * 0.5)
        page.locator("#save").tap()
        expect(page.locator("#status")).to_contain_text("Маска сохранена")
        browser.close()
    surface = read_grant(settings, token)[4]
    from app.services.project_media import ProjectMedia

    with connect_database(settings) as db:
        data = ProjectMedia(db, settings.blob_root, owner).brush_asset(revision, surface, 1, "mask")
    with Image.open(BytesIO(data)) as result:
        assert result.getpixel((60, 40)) == 255  # The first erasure was undone.
        assert result.getpixel((84, 40)) == 0  # The second erasure was saved.
        assert result.getpixel((10, 10)) == 0
