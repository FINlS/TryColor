"""Telegram interface to digital colors and personal projects."""

from argparse import ArgumentParser
from dataclasses import dataclass
from getpass import GetPassWarning, getpass
import json
import os
import re
from secrets import token_hex
import struct
import sys
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener
import warnings
import zlib

import psycopg
from pydantic import ValidationError

from app.color_science.conversion import DIGITAL_PROFILE, DigitalColor, resolve_color, srgb_to_hsv
from app.color_science.difference import delta_e00, delta_e76
from app.core.config import TelegramSettings
from app.core.database import connect_database
from app.core.readiness import SchemaNotReady, check_database, check_storage
from app.miniapp_auth import public_miniapp_url
from app.repositories.media import Asset, MediaError
from app.services.telegram_favorites import COMMANDS as FAVORITE_COMMANDS, favorite_reply
from app.services.telegram_media import MEDIA_COMMANDS, format_matches, media_reply
from app.services.telegram_projects import COMMANDS, project_reply
from app.telegram_ui import TelegramUI

_HELP = (
    "ColorReality\n"
    "Preview one color: /color #809070 (or send just #809070).\n"
    "Compare two colors: /compare #809070 #B0A090\n"
    "Also accepted: rgb 128 144 112, hsv 45 0.5 0.7, lab 60 20 30, xyz 0.3 0.4 0.2.\n"
    "Use | between two colors with coordinates. Lab and XYZ use D65/2 degrees.\n"
    "Projects: /newproject Living room, /projects, /project ID,\n"
    "/renameproject ID New name, /deleteproject ID.\n"
    "Photos, masks and repainting: /media. Catalog: /match #809070 or /match demo #809070.\n"
    "Save a swatch: /favorite #809070. View saved swatches: /favorites.\n"
    "Digital preview only. Check a physical paint sample before buying."
)


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    image: bytes | None = None


def _parse_color(text: str) -> DigitalColor:
    parts = text.split()
    if len(parts) == 1:
        return resolve_color("hex", parts[0])
    if len(parts) != 4:
        raise ValueError("Expected a color and three coordinates")
    space = parts[0].lower()
    x, y, z = map(float, parts[1:])
    if space == "rgb" and all(v.is_integer() for v in (x, y, z)):
        return resolve_color("srgb", (x / 255, y / 255, z / 255))
    if space == "hsv":
        return resolve_color("hsv", (x, y, z))
    if space == "lab":
        return resolve_color("lab", (x, y, z), profile=DIGITAL_PROFILE)
    if space == "xyz":
        return resolve_color("xyz", (x, y, z), profile=DIGITAL_PROFILE)
    raise ValueError("Unsupported color syntax")


def _swatches(colors: tuple[DigitalColor, ...]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    width = 240 * len(colors)
    row = b"\0" + b"".join(bytes.fromhex(color.hex[1:]) * 240 for color in colors)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 160, 8, 2, 0, 0, 0))
        + chunk(b"sRGB", b"\0")
        + chunk(b"IDAT", zlib.compress(row * 160))
        + chunk(b"IEND", b"")
    )


def reply_to(text: str, username: str) -> Reply | None:
    text = text.strip()
    if not text or len(text) > 256:
        return None
    command, *args = text.split(maxsplit=1)
    command, _, target = command.lower().partition("@")
    if target and target != username.lower():
        return None
    if command in ("/start", "/help"):
        return Reply(_HELP)

    value = args[0] if args else ""
    try:
        if command == "/compare":
            values = value.split("|") if "|" in value else value.split()
            if len(values) != 2:
                raise ValueError("Expected two colors")
            left, right = map(_parse_color, values)
            first, second = left.effective_lab, right.effective_lab
            text = (
                f"Left: {left.hex}\nRight: {right.hex}\n"
                f"\u0394E00: {delta_e00(first, second):.4f}\n\u0394E76: {delta_e76(first, second):.4f}\n"
                "Comparison of displayed digital colors (sRGB, D65/2 degrees)."
            )
            if not left.in_srgb_gamut or not right.in_srgb_gamut:
                text += "\nAt least one input was mapped into sRGB."
            return Reply(text, _swatches((left, right)))

        if command != "/color" and not text.startswith("#"):
            return Reply(_HELP)
        color = _parse_color(value if command == "/color" else text)
        rgb = tuple(bytes.fromhex(color.hex[1:]))
        h, s, v = srgb_to_hsv(color.srgb)
        lightness, a, b = color.effective_lab
        caption = (
            f"{color.hex}\nRGB (8-bit): {rgb[0]} {rgb[1]} {rgb[2]}\n"
            f"HSV: {h:.1f} {s:.3f} {v:.3f}\n"
            f"Lab (D65/2 degrees): {lightness:.2f} {a:.2f} {b:.2f}\nDigital preview only."
        )
        if not color.in_srgb_gamut:
            caption += "\nOutside sRGB; the displayed color has reduced chroma."
        return Reply(caption, _swatches((color,)))
    except ValueError:
        return Reply("Invalid color or coordinates.\n\n" + _HELP)


class TelegramError(Exception):
    def __init__(self, code: int = 0, retry_after: int = 0, *, method: str = "", reason: str = ""):
        self.code = code
        self.retry_after = retry_after
        self.method = method
        self.reason = reason


class UploadBudget:
    """Bound uploads per sender and across the single polling process."""

    def __init__(self):
        self._minute = -1
        self._total = 0
        self._senders: dict[int, int] = {}

    def take(self, sender: int) -> bool:
        minute = int(monotonic()) // 60
        if minute != self._minute:
            self._minute = minute
            self._total = 0
            self._senders.clear()
        count = self._senders.get(sender, 0)
        if count >= 4 or self._total >= 20:
            return False
        self._senders[sender] = count + 1
        self._total += 1
        return True


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Telegram:
    def __init__(self, token: str):
        self._base = f"https://api.telegram.org/bot{token}/"
        self._files = f"https://api.telegram.org/file/bot{token}/"
        self._opener = build_opener(_NoRedirect())

    def call(self, method: str, payload: dict, *, photo: bytes | None = None, document: Asset | None = None):
        if photo is None and document is None:
            body = json.dumps(payload).encode()
            content_type = "application/json"
        else:
            boundary = token_hex(16)
            fields = [
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{_form_value(value)}\r\n'.encode()
                for key, value in payload.items()
            ]
            if document is None:
                field, filename, mime, data = "photo", "swatch.png", "image/png", photo
            else:
                extension = {"image/png": "png", "image/jpeg": "jpg", "image/heic": "heic", "image/heif": "heif"}.get(document.mime, "bin")
                field, filename, mime, data = "document", f"colorreality.{extension}", document.mime, document.data
            fields.append((
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                f'Content-Type: {mime}\r\n\r\n'
            ).encode() + data + f"\r\n--{boundary}--\r\n".encode())
            body = b"".join(fields)
            content_type = f"multipart/form-data; boundary={boundary}"

        request = Request(self._base + method, data=body, headers={"Content-Type": content_type})
        status = 0
        try:
            try:
                response = self._opener.open(request, timeout=35)
            except HTTPError as error:
                status = error.code
                response = error
            with response:
                result = json.loads(response.read(2 * 1024 * 1024))
        except (URLError, OSError, ValueError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            raise TelegramError(status, method=method, reason=type(cause).__name__) from None
        if not isinstance(result, dict):
            raise TelegramError(status, method=method, reason="invalid_response")
        if result.get("ok") is not True or "result" not in result:
            code = result.get("error_code", status)
            parameters = result.get("parameters")
            retry_after = parameters.get("retry_after", 0) if isinstance(parameters, dict) else 0
            raise TelegramError(
                code if type(code) is int else status,
                retry_after if type(retry_after) is int and retry_after > 0 else 0,
                method=method,
            )
        return result["result"]

    def download(self, file_id: str, limit: int) -> bytes:
        if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", file_id):
            raise MediaError("Invalid Telegram attachment.")
        metadata = self.call("getFile", {"file_id": file_id})
        path = metadata.get("file_path", "") if isinstance(metadata, dict) else ""
        if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", path) or any(p in {".", ".."} for p in path.split("/")):
            raise MediaError("Telegram did not provide a usable attachment.")
        if metadata.get("file_size", 0) > limit:
            raise MediaError(f"File exceeds {limit // 1024**2} MiB.")
        try:
            with self._opener.open(self._files + quote(path), timeout=20) as reply:
                if int(reply.headers.get("Content-Length", "0")) > limit:
                    raise MediaError(f"File exceeds {limit // 1024**2} MiB.")
                data = reply.read(limit + 1)
        except MediaError:
            raise
        except (OSError, ValueError):
            raise TelegramError from None
        if not 0 < len(data) <= limit:
            raise MediaError("File is empty or exceeds the size limit.")
        return data


def _form_value(value):
    return value if isinstance(value, (str, int)) and not isinstance(value, bool) else json.dumps(value)


def _handle_update(bot: Telegram, update: dict, username: str, settings: TelegramSettings, budget: UploadBudget | None = None, ui: TelegramUI | None = None) -> bool:
    if ui is not None and ui.handle(bot, update, username):
        return True
    message = update.get("message", {})
    chat = message.get("chat", {})
    sender = message.get("from", {})
    sender_id = sender.get("id")
    text = message.get("text") or message.get("caption")
    if (chat.get("type") != "private" or type(sender_id) is not int
            or not 0 < sender_id < 2**52 or sender_id != chat.get("id") or sender.get("is_bot")
            or not isinstance(text, str) or not 0 < len(text.strip()) <= 256):
        return False
    parts = text.split(maxsplit=1)
    command, _, target = parts[0].lower().partition("@")
    if target and target != username.lower():
        return False
    args = parts[1] if len(parts) > 1 else ""
    if command in COMMANDS:
        reply = Reply(project_reply(settings, sender_id, command, args))
    elif command in FAVORITE_COMMANDS:
        reply = Reply(favorite_reply(settings, sender_id, command, args, _parse_color))
    elif command in MEDIA_COMMANDS:
        def download(file_id: str, limit: int) -> bytes:
            if budget is not None and not budget.take(sender_id):
                raise MediaError("Upload limit reached. Try again in a minute.")
            return bot.download(file_id, limit)

        try:
            result = media_reply(settings, sender_id, command, args, message=message, download=download, parse_color=_parse_color)
        except TelegramError as error:
            if error.code in {401, 409}:
                raise
            result = None
        if isinstance(result, Asset):
            bot.call("sendDocument", {"chat_id": chat["id"], "caption": "Original bytes received from Telegram. May contain EXIF."}, document=result)
            return True
        if result is not None and result.data is not None:
            bot.call("sendDocument", {"chat_id": chat["id"], "caption": result.text}, document=Asset(result.data, "image/png"))
            return True
        reply = Reply(result.text if result is not None else "Could not download the attachment. Try sending it again.")
    elif command == "/match":
        mode, _, value = args.partition(" ")
        if mode not in {"official", "demo"}:
            mode, value = "official", args
        try:
            sample = _parse_color(value)
            with connect_database(settings) as db:
                reply = Reply(f"Query: {sample.hex} (digital input).\n" + format_matches(db, sample.effective_lab, mode))
        except ValueError:
            reply = Reply("Use /match #809070 or /match demo #809070.")
        except psycopg.Error:
            reply = Reply("Catalog is temporarily unavailable.")
    else:
        reply = reply_to(text, username)
    if reply is None:
        return False
    if reply.image is None:
        bot.call("sendMessage", {"chat_id": chat["id"], "text": reply.text})
    else:
        bot.call("sendPhoto", {"chat_id": chat["id"], "caption": reply.text}, photo=reply.image)
    return True


_FATAL_TELEGRAM_CODES = {401, 403, 404, 409}


def _report_api_error(operation: str, error: TelegramError) -> None:
    status = f"code={error.code}" if error.code else "no API status"
    if error.reason:
        status += f", {error.reason}"
    print(f"Telegram {error.method or operation} failed ({status}).", file=sys.stderr, flush=True)


def run(bot: Telegram, settings: TelegramSettings, *, diagnostics: bool = False) -> None:
    delay = 3
    while True:
        try:
            username = bot.call("getMe", {})["username"]
            break
        except TelegramError as error:
            if error.code in _FATAL_TELEGRAM_CODES or error.code == 400:
                raise
            _report_api_error("getMe", error)
            sleep(max(delay, error.retry_after))
            delay = min(delay * 2, 60)
    try:
        bot.call("setMyCommands", {"commands": [{"command": "start", "description": "Открыть главное меню"},
                                               {"command": "help", "description": "Как пользоваться ботом"}]})
    except TelegramError as error:
        if error.code in _FATAL_TELEGRAM_CODES:
            raise
    if launch := public_miniapp_url(settings):
        try:
            bot.call("setChatMenuButton", {"menu_button": {"type": "web_app", "text": "ColorReality", "web_app": {"url": launch}}})
        except TelegramError as error:
            if error.code in (401, 404):
                raise
            _report_api_error("setChatMenuButton", error)
    offset = 0
    budget = UploadBudget()
    ui = TelegramUI(settings, budget)
    connected = False
    delay = 3
    while True:
        try:
            updates = bot.call("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]})
        except TelegramError as error:
            if error.code in _FATAL_TELEGRAM_CODES or error.code == 400:
                raise
            _report_api_error("getUpdates", error)
            sleep(max(delay, error.retry_after))
            delay = min(delay * 2, 60)
            continue
        if not connected:
            print(f"Listening as @{username}. Press Ctrl+C to stop.", flush=True)
            connected = True
        delay = 3
        if diagnostics and not updates:
            print("Telegram poll OK: no incoming updates.", flush=True)
        for update in updates:
            if diagnostics:
                text = update.get("message", {}).get("text")
                is_start = isinstance(text, str) and text.strip().lower().split(maxsplit=1)[:1] in (
                    ["/start"], [f"/start@{username.lower()}"], ["старт"],
                )
                kind = "start" if is_start else "button" if "callback_query" in update else "message"
                print(f"Telegram received: {kind}.", flush=True)
            try:
                handled = _handle_update(bot, update, username, settings, budget, ui)
            except TelegramError as error:
                if error.code in (401, 404, 409):
                    raise
                _report_api_error("reply", error)
                if error.retry_after:
                    sleep(error.retry_after)
            else:
                if diagnostics:
                    result = "response confirmed" if handled else "ignored"
                    print(f"Telegram {kind}: {result}.", flush=True)
            offset = update["update_id"] + 1


def main() -> int:
    parser = ArgumentParser(description="Run the ColorReality Telegram bot.")
    parser.add_argument("--check", action="store_true", help="Check PostgreSQL and media storage without contacting Telegram.")
    parser.add_argument("--diagnostics", action="store_true", help="Print polling and reply outcomes without logging user data.")
    args = parser.parse_args()
    try:
        settings = TelegramSettings()
        try:
            from app.brush_links import brush_base

            launch = public_miniapp_url(settings)
            legacy_brush = launch is None and brush_base(settings) is not None
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 1
        check_database(settings)
        check_storage(settings)
        if args.check:
            print("Telegram bot prerequisites ready: PostgreSQL schema and private media directory.")
            if launch:
                print(f"Mini App configured: forward /miniapp and /miniapp/* to 127.0.0.1:{settings.mini_app_port} over HTTPS.")
            return 0
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                token = getpass("BotFather token (hidden): ").strip()
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,120}", token):
            print("A valid BotFather token is required.", file=sys.stderr)
            return 1
        if launch:
            from app.miniapp_web import serve_miniapp

            with serve_miniapp(settings, token) as port:
                print(f"Mini App listener: 127.0.0.1:{port}/miniapp/ (requires HTTPS proxy).", flush=True)
                run(Telegram(token), settings, diagnostics=args.diagnostics)
        elif legacy_brush:
            from app.brush_web import serve_brush

            with serve_brush(settings, settings.brush_port):
                run(Telegram(token), settings, diagnostics=args.diagnostics)
        else:
            run(Telegram(token), settings, diagnostics=args.diagnostics)
    except KeyboardInterrupt:
        return 0
    except (EOFError, GetPassWarning):
        print("Run from an interactive terminal or provide TELEGRAM_BOT_TOKEN securely.", file=sys.stderr)
        return 1
    except ValidationError:
        print("Set the PostgreSQL environment variables and BLOB_ROOT before starting the bot.", file=sys.stderr)
        return 1
    except (psycopg.Error, SchemaNotReady):
        print("PostgreSQL is unavailable or not migrated. Check the connection and run alembic upgrade head.", file=sys.stderr)
        return 1
    except OSError:
        print("Check the private media directory and the local editor port.", file=sys.stderr)
        return 1
    except TelegramError as error:
        message = {
            401: "Telegram rejected the bot token.",
            403: "Telegram denied access to the bot.",
            404: "Telegram rejected the bot token or endpoint.",
            409: "Telegram polling conflicts with another instance or an active webhook.",
        }.get(error.code, "Could not connect to the Telegram Bot API.")
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
