"""Russian, button-first Telegram flow. Saved objects live in PostgreSQL."""

from collections import OrderedDict
from dataclasses import dataclass, field
from io import BytesIO
from secrets import token_urlsafe
from time import monotonic

from PIL import Image, ImageDraw, ImageFont
import psycopg

from app.brush_links import brush_url
from app.color_science.conversion import resolve_color, srgb_to_hex
from app.color_science.difference import delta_e00, delta_e76
from app.core.database import connect_database
from app.image_processing.core import ImageProcessingError, encode_png
from app.image_processing.smart_mask import MAX_POINTS, SmartSegmenter
from app.miniapp_auth import public_miniapp_url
from app.palette import DEMO_NAMES, PALETTE
from app.repositories import media, projects
from app.services.catalog import search_catalog
from app.services.project_media import ProjectMedia
from app.services.telegram_favorites import save_favorite
from app.services.telegram_projects import project_name

MENU = "Главное меню"
_PRIVACY = (
    "Фотография передаётся Telegram и сохраняется в приватном хранилище ColorReality. "
    "Чтобы Telegram не сжал оригинал, отправьте его как файл. Оригинал может содержать метаданные. "
    "Удаление в боте не удаляет копии из переписки Telegram."
)
_DISCLAIMER = "Это цифровой предпросмотр. Перед покупкой проверьте физический выкрас."
_NAMES = {hex_value: label for label, hex_value in PALETTE}


def _label(hex_value):
    return _NAMES.get(hex_value, "Свой оттенок")


def _palette_image():
    picture = Image.new("RGB", (720, 200))
    draw = ImageDraw.Draw(picture)
    for i, (_, value) in enumerate(PALETTE):
        x, y = i % 3 * 240, i // 3 * 50
        draw.rectangle((x, y, x + 239, y + 49), fill=value)
    return encode_png(picture)


def _view(data, *, limit=1200):
    with Image.open(BytesIO(data)) as image:
        picture = image.convert("RGB")
    picture.thumbnail((limit, limit))
    # Telegram rejects extremely narrow or tiny sendPhoto rasters.
    w, h = picture.size
    canvas = Image.new("RGB", (max(w, 48, (h + 9) // 10), max(h, 48, (w + 9) // 10)), (245, 241, 233))
    canvas.paste(picture, ((canvas.width - w) // 2, (canvas.height - h) // 2))
    return encode_png(canvas)


def _cells(box):
    x0, y0, x1, y1 = box
    cols, rows = min(3, x1 - x0), min(3, y1 - y0)
    return [[(x0 + c * (x1 - x0) // cols, y0 + r * (y1 - y0) // rows,
              x0 + (c + 1) * (x1 - x0) // cols, y0 + (r + 1) * (y1 - y0) // rows)
             for c in range(cols)] for r in range(rows)]


def _grid(data, box, cells, hints=()):
    with Image.open(BytesIO(data)) as image:
        picture = image.convert("RGB").crop(box)
    w, h = picture.size
    scale = min(900 / max(w, h), max(1.0, 240 / min(w, h)))
    picture = picture.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(picture)
    font = ImageFont.load_default(size=24)
    for r, row in enumerate(cells):
        for c, (x0, y0, x1, y1) in enumerate(row):
            x, y = (x0 - box[0]) * picture.width / w, (y0 - box[1]) * picture.height / h
            right, bottom = (x1 - box[0]) * picture.width / w - 1, (y1 - box[1]) * picture.height / h - 1
            draw.rectangle((x, y, max(x, right), max(y, bottom)), outline="white", width=2)
            draw.text(((x + right) / 2, (y + bottom) / 2), f"{chr(65 + r)}{c + 1}",
                      font=font, anchor="mm", fill="white", stroke_width=3, stroke_fill="black")
    for x, y, label in hints:
        if box[0] <= x < box[2] and box[1] <= y < box[3]:
            x, y = (x - box[0] + 0.5) * picture.width / w, (y - box[1] + 0.5) * picture.height / h
            draw.ellipse((x - 7, y - 7, x + 7, y + 7), fill="#25DCAC" if label else "#E85759", outline="white", width=2)
    return _view(encode_png(picture))


@dataclass(slots=True)
class Screen:
    buttons: dict = field(default_factory=dict)
    text_action: tuple | None = None
    upload_project: object = None
    time: float = field(default_factory=monotonic)


class TelegramUI:
    def __init__(self, settings, budget):
        self.settings, self.budget = settings, budget
        model_dir = settings.smart_mask_dir if settings is not None else None
        self.segmenter = SmartSegmenter(model_dir, backend=settings.smart_mask_backend) if model_dir is not None else None
        self.screens = OrderedDict()

    def _send(self, bot, chat, text, rows=(), *, photo=None, document=None, text_action=None, upload_project=None, main=False):
        screen = Screen(text_action=text_action, upload_project=upload_project)
        if not main and not any(button[1] == "menu" for row in rows for button in row):
            rows = [*rows, [("В меню", "menu")]]
        keyboard = []
        for row in rows:
            keys = []
            for label, *action in row:
                if action[0] == "open_url":
                    keys.append({"text": label[:60], "url": action[1]})
                    continue
                if action[0] == "web_app":
                    keys.append({"text": label[:60], "web_app": {"url": action[1]}})
                    continue
                key = "cr:" + token_urlsafe(12)
                screen.buttons[key] = tuple(action)
                keys.append({"text": label[:60], "callback_data": key})
            keyboard.append(keys)
        payload = {"chat_id": chat, "reply_markup": {"inline_keyboard": keyboard}}
        if document is not None:
            bot.call("sendDocument", payload | {"caption": text}, document=document)
        elif photo is not None:
            bot.call("sendPhoto", payload | {"caption": text}, photo=_view(photo))
        else:
            bot.call("sendMessage", payload | {"text": text})
        self.screens[chat] = screen
        self.screens.move_to_end(chat)
        if len(self.screens) > 1000:
            self.screens.popitem(last=False)

    def menu(self, bot, chat, text="ColorReality: примерьте цвет на своей фотографии."):
        launch = public_miniapp_url(self.settings)
        first = [[("Открыть ColorReality", "web_app", launch)]] if launch else []
        self._send(bot, chat, text, first + [[("Мои проекты", "projects", 1), ("Создать проект", "new")],
                                    [("Палитра", "palette", None, None, 1), ("Сравнить цвета", "compare_palette", None)],
                                    [("Как пользоваться", "help")]], main=True)

    def handle(self, bot, update, username):
        query = update.get("callback_query")
        message = query.get("message", {}) if query else update.get("message", {})
        sender = (query or message).get("from", {})
        chat = message.get("chat", {})
        user = sender.get("id")
        if (type(user) is not int or not 0 < user < 2**52 or chat.get("type") != "private"
                or chat.get("id") != user or sender.get("is_bot")):
            return False
        state = self.screens.get(user)
        if state is not None and monotonic() - state.time > 3600:
            state = None
        text = message.get("text")
        if query:
            action = state.buttons.get(query.get("data")) if state else None
            ack = {"callback_query_id": query["id"]}
            if not action:
                bot.call("answerCallbackQuery", ack | {"text": "Эта кнопка устарела. Откройте новое меню."})
                if not state or not state.buttons:
                    self.menu(bot, user)
                return True
            if action[0] == "smart_preview" and len(action[3]) == 1 and len(action) == 4:
                ack["text"] = "Первый анализ фото может занять несколько десятков секунд."
            bot.call("answerCallbackQuery", ack)
            # A timed-out reply must not make an already committed edit repeatable.
            state.buttons.clear()
        elif isinstance(text, str) and text.strip().startswith("/"):
            command, _, target = text.split(maxsplit=1)[0].lower().partition("@")
            if target and target != username.lower():
                return False
            if command not in {"/start", "/help", "/menu"}:
                return False
            action = ("help",) if command == "/help" else ("menu",)
        elif isinstance(text, str) and text.strip().casefold() in {MENU.casefold(), "старт"}:
            action = ("menu",)
        elif state and state.upload_project:
            if isinstance(message.get("caption"), str) and message["caption"].lstrip().startswith("/"):
                return False
            if message.get("photo") or message.get("document"):
                action = ("receive", state.upload_project, message)
            else:
                self._send(bot, user, "Прикрепите одно фото или файл.", [[("К проекту", "project", state.upload_project)]], upload_project=state.upload_project)
                return True
        elif state and state.text_action and isinstance(text, str):
            action = state.text_action + (text,)
        elif isinstance(text, str) and text.startswith("#"):
            return False
        elif isinstance(message.get("caption"), str) and message["caption"].lstrip().startswith("/"):
            return False
        else:
            action = ("menu",)

        if not query and action[0] in {"create", "rename"}:
            state.text_action = None
        try:
            self.dispatch(bot, user, action)
        except ImageProcessingError as exc:
            advice = {
                "invalid_point": "Выбранная точка не попала на фото. Выберите соседнюю клетку.",
                "image_too_large": "Файл слишком большой. Максимум 20 МБ.",
                "image_dimensions_exceeded": "Фото слишком большое по размеру. Уменьшите его и отправьте снова.",
                "insufficient_samples": "Для оценки цвета не хватило подходящих пикселей. Выберите большую, равномерно освещённую область.",
            }.get(exc.code, "Не удалось обработать изображение или область. Попробуйте обычное SDR-фото JPEG или PNG.")
            self._error(bot, user, advice, action)
        except media.MediaError:
            self._error(bot, user, "Не удалось выполнить действие. Объект мог быть удалён, маска изменилась или хранилище заполнено.", action)
        except (psycopg.Error, OSError):
            self._error(bot, user, "Хранилище временно недоступно. Проверьте сохранённые данные перед повтором.", action)
        return True

    def _error(self, bot, user, text, action):
        if action[0] == "receive":
            self._send(bot, user, text, [[("К проекту", "project", action[1])]], upload_project=action[1])
        else:
            self.menu(bot, user, text)

    def dispatch(self, bot, user, action):
        kind, *args = action
        if kind == "menu":
            self.menu(bot, user)
            return
        if kind == "help":
            self._send(bot, user, "Создайте проект, отправьте фото и выберите поверхность по сетке. Затем выберите цвет в палитре и сохраните результат.\n\n" + _DISCLAIMER,
                       [[("Мои проекты", "projects", 1)], [("В меню", "menu")]])
            return
        if kind == "compare_palette":
            first, = args
            buttons = [(name, "compare_palette", value) if first is None else (name, "compare_colors", first, value)
                       for name, value in PALETTE]
            rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
            title = "Выберите первый цвет." if first is None else f"Первый цвет: {_label(first)}. Выберите второй."
            self._send(bot, user, title, rows, photo=_palette_image())
            return
        if kind == "compare_colors":
            first, second = args
            a, b = (resolve_color("hex", value).effective_lab for value in args)
            picture = Image.new("RGB", (600, 200), first)
            picture.paste(second, (300, 0, 600, 200))
            text = (f"Слева: {_label(first)}. Справа: {_label(second)}.\n"
                    f"Разница ΔE00: {delta_e00(a, b):.2f}. ΔE76: {delta_e76(a, b):.2f}.\n" + _DISCLAIMER)
            self._send(bot, user, text, [[("Выбрать другие цвета", "compare_palette", None)]], photo=encode_png(picture))
            return
        if kind == "receive":
            self.receive(bot, user, *args)
            return

        with connect_database(self.settings) as db:
            owner = projects.telegram_owner(db, user, create_if_missing=kind in {"create", "favorite"})
            screen = self._screen(db, owner, kind, args)
        text, rows, options = screen
        self._send(bot, user, text, rows, **options)

    def _screen(self, db, owner, kind, args):
        service = ProjectMedia(db, self.settings.blob_root, owner) if owner else None
        options = {}
        home = [("В меню", "menu")]
        if kind == "projects":
            page, = args
            entries = projects.list_projects(db, owner, 11, (page - 1) * 10) if owner else []
            rows = [[(p["name"], "project", p["id"])] for p in entries[:10]]
            self._pages(rows, page, len(entries), "projects")
            return ("Мои проекты" if entries else "Здесь пока нет проектов."), rows + [[("Создать проект", "new")], home], options
        if kind == "new":
            return "Напишите название проекта, например «Гостиная».", [[("Отмена", "projects", 1)]], {"text_action": ("create",)}
        if kind in {"create", "rename"}:
            try:
                name = project_name(args[-1])
            except ValueError:
                return "Введите название от 1 до 120 символов, без переноса строки.", [home], {"text_action": (kind, *args[:-1])}
            p = projects.create(db, owner, name) if kind == "create" else projects.rename(db, owner, args[0], name)
            return self._project(p)
        if kind == "project":
            return self._project(projects.get(db, owner, args[0]))
        if kind in {"ask_rename", "upload", "consent", "confirm_project", "delete_project"}:
            project, = args
            self._require(projects.get(db, owner, project))
            back = [("К проекту", "project", project)]
            if kind == "ask_rename":
                return "Напишите новое название проекта.", [back], {"text_action": ("rename", project)}
            if kind == "confirm_project":
                return "Удалить проект вместе с фото и вариантами?", [[("Да, удалить проект", "delete_project", project)], back], options
            if kind == "delete_project":
                projects.delete(db, owner, project)
                return "Проект удалён.", [[("Мои проекты", "projects", 1)], home], options
            if kind == "consent":
                db.execute("UPDATE public.user_settings SET telegram_media_consent = true WHERE user_id = %s", (owner,))
            if not self._consent(db, owner):
                return _PRIVACY, [[("Согласен, загрузить фото", "consent", project)], back], options
            return "Отправьте одно фото или прикрепите JPEG, PNG или HEIC как файл. Подпись не нужна.", [back], {"upload_project": project}
        if kind in {"images", "surfaces", "variants", "compare_list"}:
            return self._listing(service, kind, args)
        if kind == "photo":
            project, revision = args
            preview = service.preview(revision)
            return "Фото открыто. Выберите следующее действие.", [
                [("Выделить поверхность", "grid", project, revision, None)],
                *self._brush_rows(owner, project, revision),
                *([[('Умное выделение', 'smart_grid', project, revision, (), 1, None)]] if self.segmenter is not None else []),
                [("Поверхности", "surfaces", project, revision, 1), ("Варианты", "variants", project, revision, 1)],
                [("Повернуть вправо", "rotate", project, revision), ("Оригинал", "original", project, revision)],
                [("Обрезать фото", "crop_grid", project, revision, None)],
                [("Удалить фото", "confirm_photo", project, revision)], [("К проекту", "project", project)],
            ], {"photo": preview.data}
        if kind == "rotate":
            project, revision = args
            result = service.revise(revision, None, 90, relative=True)
            return self._screen(db, owner, "photo", (project, result.resource_id))
        if kind == "crop_grid":
            project, revision, first = args
            preview = service.preview(revision)
            with Image.open(BytesIO(preview.data)) as picture:
                box = (0, 0, picture.width, picture.height)
            cells = _cells(box)
            rows = [[(f"{chr(65 + r)}{c + 1}", "crop_apply" if first else "crop_grid", project, revision,
                      *((first, cell) if first else (cell,))) for c, cell in enumerate(row)] for r, row in enumerate(cells)]
            title = "Нажмите клетку, где должен быть нижний правый угол." if first else "Нажмите клетку, где должен быть верхний левый угол."
            return title, rows + [[("Отмена", "photo", project, revision)]], {"photo": _grid(preview.data, box, cells)}
        if kind == "crop_apply":
            project, revision, first, last = args
            if last[0] < first[0] or last[1] < first[1]:
                return "Нижний правый угол не может быть выше или левее первого. Попробуйте снова.", [
                    [("Выбрать угол", "crop_grid", project, revision, first), ("К фото", "photo", project, revision)],
                ], options
            x, y, _, _ = first
            result = service.revise(revision, (x, y, last[2] - x, last[3] - y), 0, relative=True)
            _, rows, options = self._screen(db, owner, "photo", (project, result.resource_id))
            return "Фото обрезано. Исходник и предыдущие версии сохранены.", rows, options
        if kind == "original":
            project, revision = args
            return "Исходный файл, полученный от Telegram. Он может содержать метаданные.", [
                [("К фото", "photo", project, revision)],
            ], {"document": service.original(revision)}
        if kind == "smart_grid":
            project, revision, hints, label, box = args
            preview = service.preview(revision)
            if box is None:
                with Image.open(BytesIO(preview.data)) as picture:
                    box = (0, 0, picture.width, picture.height)
            cells = _cells(box)
            rows = [[(f"{chr(65 + r)}{c + 1}", "smart_cell", project, revision, hints, label, cell)
                     for c, cell in enumerate(row)] for r, row in enumerate(cells)]
            rows.append([("К маске", "smart_preview", project, revision, hints)] if hints else [("К фото", "photo", project, revision)])
            title = "Выберите клетку с участком стены." if label else "Выберите клетку с тем, что нужно исключить."
            return title, rows, {"photo": _grid(preview.data, box, cells, hints)}
        if kind == "smart_cell":
            project, revision, hints, label, cell = args
            x0, y0, x1, y1 = cell
            x, y = (x0 + x1 - 1) // 2, (y0 + y1 - 1) // 2
            updated = tuple(p for p in hints if p[:2] != (x, y)) + ((x, y, label),)
            rows = []
            if len(updated) <= MAX_POINTS and any(point[2] for point in updated):
                rows.append([("Использовать центр клетки", "smart_preview", project, revision, updated)])
            if x1 - x0 > 1 or y1 - y0 > 1:
                rows.append([("Уточнить точку", "smart_grid", project, revision, hints, label, cell)])
            rows.append([("Выбрать другую клетку", "smart_grid", project, revision, hints, label, None)])
            preview = service.preview(revision)
            return "Используйте центр клетки или приблизьте её, чтобы указать точку точнее.", rows, {"photo": _grid(preview.data, cell, _cells(cell), updated)}
        if kind in {"smart_preview", "smart_save"}:
            project, revision, hints, *flags = args
            fill = bool(flags and flags[0])
            try:
                if self.segmenter is None:
                    raise ImageProcessingError("smart_unavailable", "Local model not configured.")
                result = service.smart_mask(revision, self.segmenter, hints, save=kind == "smart_save", fill_small_holes=fill)
            except ImageProcessingError as error:
                if error.code not in {"smart_unavailable", "smart_empty"}:
                    raise
                title = ("Умное выделение сейчас недоступно." if error.code == "smart_unavailable" else
                         "Модель не нашла подходящего контура. Выберите другую точку.")
                rows = [[("Обычное выделение", "grid", project, revision, None)], [("К фото", "photo", project, revision)]]
                if error.code == "smart_empty":
                    rows.insert(0, [("Начать заново", "smart_grid", project, revision, (), 1, None)])
                return title, rows, options
            if kind == "smart_save":
                return self._surface_screen(owner, project, revision, result.resource_id, 1, result.data, "Выделение сохранено.")
            rows = [[("Сохранить выделение", "smart_save", project, revision, hints, fill)],
                    [("Сохранить мелкие отверстия" if fill else "Заполнить мелкие зазоры", "smart_preview", project, revision, hints, not fill)]]
            if len(hints) < MAX_POINTS:
                rows.append([("Это стена", "smart_grid", project, revision, hints, 1, None),
                             ("Это лишнее", "smart_grid", project, revision, hints, 0, None)])
            if len(hints) > 1 and any(p[2] for p in hints[:-1]):
                rows.append([("Убрать последнюю точку", "smart_preview", project, revision, hints[:-1])])
            rows.append([("Начать заново", "smart_grid", project, revision, (), 1, None),
                         ("Обычное выделение", "grid", project, revision, None)])
            return (f"Умное выделение: {result.coverage_percent:.1f}% фото. Проверьте контур перед сохранением. "
                    f"Подсказок: {len(hints)} из {MAX_POINTS}." + (" Заполнение мелких зазоров включено." if fill else "")), rows, {"photo": result.data}
        if kind in {"grid", "brush_grid"}:
            project, revision, box, *brush = args
            preview = service.preview(revision)
            if brush:
                surface, version, _ = brush
                preview = service.show_mask(surface, version)
            if box is None:
                with Image.open(BytesIO(preview.data)) as picture:
                    box = (0, 0, picture.width, picture.height)
            cells = _cells(box)
            rows = [[(f"{chr(65 + r)}{c + 1}", "brush_cell", project, revision, cell, *brush) if brush
                     else (f"{chr(65 + r)}{c + 1}", "selection", project, revision, cell, 12)
                     for c, cell in enumerate(row)] for r, row in enumerate(cells)]
            back = ("К поверхности", "surface", project, revision, surface, version) if brush else ("К фото", "photo", project, revision)
            if not brush:
                rows.append([("Вся область (всё фото)", "selection", project, revision, None, 12, "full")])
            rows.append([("Показать всю сетку", kind, project, revision, None, *brush), back])
            return "Нажмите клетку, центр которой попадает на нужный участок.", rows, {"photo": _grid(preview.data, box, cells)}
        if kind == "brush_cell":
            project, revision, cell, surface, version, operation = args
            label = "Добавить участок" if operation == "add" else "Убрать участок"
            preview = service.show_mask(surface, version)
            return f"{label}: выберите размер кисти.", [
                [(size, "brush_apply", *args, scale) for size, scale in (("Малая", 4), ("Средняя", 2), ("Большая", 1))],
                [("Вся клетка", "brush_apply", *args, None)],
                [("Уточнить клетку", "brush_grid", project, revision, cell, surface, version, operation)],
                [("Отмена", "surface", project, revision, surface, version)],
            ], {"photo": _grid(preview.data, cell, _cells(cell))}
        if kind == "brush_apply":
            project, revision, (x0, y0, x1, y1), surface, version, operation, scale = args
            if scale is None:
                result = service.edit_mask(surface, version, operation, box=(x0, y0, x1, y1))
            else:
                radius = min(512, max(1, min(x1 - x0, y1 - y0) // (2 * scale)))
                result = service.edit_mask(surface, version, operation, (x0 + x1 - 1) // 2, (y0 + y1 - 1) // 2, radius)
            return self._surface_screen(owner, project, revision, surface, version + 1, result.data, "Выделение обновлено.")
        if kind == "restore_mask":
            project, revision, surface, version = args
            result = service.restore_mask(surface, version, version - 1)
            return self._surface_screen(owner, project, revision, surface, version + 1, result.data, "Предыдущее выделение восстановлено.")
        if kind in {"selection", "save_mask"}:
            project, revision, cell, tolerance, *modes = args
            mode = modes[0] if modes else "edges"
            x0, y0, x1, y1 = cell or (0, 0, 1, 1)
            result = service.suggest_mask(revision, (x0 + x1 - 1) // 2, (y0 + y1 - 1) // 2, tolerance,
                                          save=kind == "save_mask", mode=mode)
            if kind == "save_mask":
                return self._surface_screen(owner, project, revision, result.resource_id, 1, result.data, "Выделение сохранено.")
            rows = [[("Сохранить выделение", "save_mask", project, revision, cell, tolerance, mode)]]
            if mode == "full":
                title = "Выбрано всё фото. Сохраните выделение, затем при необходимости уберите лишние участки."
            else:
                title = f"Выделено {result.coverage_percent:.1f}% фото. Бирюзовый контур показывает границу маски."
                if result.coverage_percent > 90:
                    title += " Захвачено почти всё фото: проверьте, не попало ли лишнее."
                controls = [(label, "selection", project, revision, cell, value, mode)
                            for label, value in (("Строже", max(3, tolerance - 5)), ("Шире", min(30, tolerance + 5)))
                            if value != tolerance]
                if controls:
                    rows.append(controls)
                rows.append([("Подбор по цвету" if mode == "edges" else "Учитывать границы", "selection", project,
                              revision, cell, tolerance, "color" if mode == "edges" else "edges")])
                rows.append([("Уточнить область", "grid", project, revision, cell)])
            rows.append([("Выбрать другую клетку", "grid", project, revision, None), ("К фото", "photo", project, revision)])
            return title, rows, {"photo": result.data}
        if kind == "surface":
            project, revision, surface, version = args
            latest = self._require(media.mask(db, owner, surface))["version"]
            return self._surface_screen(owner, project, revision, surface, latest, service.show_mask(surface, latest).data)
        if kind == "brush_info":
            fallback = ("К поверхности", "surface", *args) if len(args) == 4 else ("К фото", "photo", *args)
            return "Рисование по фото открывается в веб-редакторе. Для него пока не настроен HTTPS-адрес. Кисть по сетке остаётся доступна.", [[fallback]], options
        if kind == "palette":
            ctx, favorite, page = args
            if favorite:
                found = db.execute("SELECT id, sample->>'hex' AS hex FROM public.telegram_color_favorites WHERE owner_id = %s ORDER BY created_at DESC, id DESC LIMIT 11 OFFSET %s",
                                   (owner, (page - 1) * 10)).fetchall() if owner else []
                # Only display bookmarks with a concrete sRGB swatch.
                rows = [[(_label(row["hex"]) + f" · цвет {(page - 1) * 10 + i + 1}", "favorite_color", ctx, row["id"], row["hex"])] for i, row in enumerate(found[:10])]
                self._pages(rows, page, len(found), "palette", ctx, True)
                return "Избранные цвета" if found else "В избранном пока пусто.", rows + [[("К палитре", "palette", ctx, None, 1)]], options
            buttons = [(label, "color", ctx, value) for label, value in PALETTE]
            rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
            return "Выберите оттенок. Порядок образцов совпадает с кнопками.", rows + [[("Избранное", "palette", ctx, True, 1)], self._color_back(ctx)], {"photo": _palette_image()}
        if kind in {"color", "favorite", "favorite_color", "unfavorite"}:
            ctx, hex_value = args[0], args[-1]
            favorite_id = args[1] if kind == "favorite_color" else None
            if kind == "favorite":
                color = resolve_color("hex", hex_value)
                favorite_id = save_favorite(db, owner, color)
                title = "Цвет добавлен в избранное." if favorite_id else "Избранное заполнено. Удалите один из сохранённых цветов."
            elif kind == "unfavorite":
                db.execute("DELETE FROM public.telegram_color_favorites WHERE owner_id = %s AND id = %s", (owner, args[1]))
                return "Цвет удалён из избранного.", [[("Избранное", "palette", ctx, True, 1)], home], options
            elif ctx and kind == "color":
                return self._draft(service, ctx, hex_value, before=False)
            else:
                title = _label(hex_value)
            rows = [[("Подобрать близкие цвета", "catalog", ctx, hex_value, "official")],
                    [("Удалить из избранного", "unfavorite", ctx, favorite_id, hex_value)] if favorite_id else [("В избранное", "favorite", ctx, hex_value)]]
            if ctx:
                rows.insert(0, [("Примерить на фото", "draft", ctx, hex_value, False)])
            return title + "\n" + _DISCLAIMER, rows + [[("К палитре", "palette", ctx, None, 1)]], {"photo": encode_png(Image.new("RGB", (420, 200), hex_value))}
        if kind == "draft":
            return self._draft(service, *args)
        if kind == "save_render":
            ctx, hex_value = args
            project, revision, surface, version = ctx
            result = service.paint(surface, version, resolve_color("hex", hex_value))
            return self._variant_screen(service, project, revision, result.resource_id, False, label="Вариант сохранён.")
        if kind == "variant":
            return self._variant_screen(service, *args)
        if kind == "compare":
            project, revision, left, right = args
            image = service.compare_variants(left, right)
            return "Сравнение двух сохранённых вариантов.\n" + _DISCLAIMER, [[("К вариантам", "variants", project, revision, 1)]], {"photo": image.data}
        if kind in {"confirm_photo", "delete_photo", "confirm_variant", "delete_variant"}:
            project, revision, *rest = args
            variant_id = rest[0] if rest else None
            if kind == "delete_photo":
                service.delete_image(revision)
                return "Фото, маски и варианты удалены из проекта.", [[("К проекту", "project", project)]], options
            if kind == "delete_variant":
                service.delete_variant(variant_id)
                return "Вариант удалён.", [[("К вариантам", "variants", project, revision, 1)]], options
            label = "Удалить фото со всеми масками и вариантами?" if not variant_id else "Удалить этот вариант?"
            back = ("К фото", "photo", project, revision) if not variant_id else ("К варианту", "variant", project, revision, variant_id, False)
            return label, [[("Да, удалить", kind.replace("confirm", "delete"), *args)], [back]], options
        if kind in {"white_balance", "save_white_balance"}:
            ctx, gains = args
            _, revision, surface, version = ctx
            red, blue = gains if gains else service.white_balance(revision)
            if kind == "save_white_balance":
                service.set_white_balance(revision, red, blue)
                return self._screen(db, owner, "estimate", (ctx, None, "official"))
            try:
                raw = service.analyze(surface, version, None)
                adjusted = service.analyze(surface, version, (red / 100, blue / 100))
                picture = Image.new("RGB", (600, 180), srgb_to_hex(raw.srgb))
                picture.paste(srgb_to_hex(adjusted.srgb), (300, 0, 600, 180))
                comparison = "Слева: без коррекции. Справа: с текущими настройками.\n"
                options = {"photo": encode_png(picture)}
            except ImageProcessingError as error:
                if error.code != "insufficient_samples":
                    raise
                comparison = "Не хватает пригодных пикселей для сравнения. Ослабьте коррекцию или смените область.\n"
            rows = [[(label, "white_balance", ctx, pair) for label, pair in choices if pair != (red, blue)]
                    for choices in (
                        (("Красный −", (max(50, red - 10), blue)), ("Красный +", (min(200, red + 10), blue))),
                        (("Синий −", (red, max(50, blue - 10))), ("Синий +", (red, min(200, blue + 10)))),
                    )]
            rows = [row for row in rows if row]
            rows += [[("Без коррекции", "white_balance", ctx, (100, 100)), ("Применить", "save_white_balance", ctx, (red, blue))],
                     self._color_back(ctx)]
            return (f"Баланс белого: красный {red}%, синий {blue}%.\n" + comparison +
                    "Настройка влияет только на оценку и подбор по фото, а не на фото или перекраску. Это не калибровка прибором."), rows, options
        if kind in {"catalog", "estimate"}:
            ctx, value, mode = args
            if value is None:
                red, blue = service.white_balance(ctx[1])
                try:
                    estimate = service.analyze(ctx[2], ctx[3], (red / 100, blue / 100))
                except ImageProcessingError as error:
                    if error.code != "insufficient_samples":
                        raise
                    return "Для оценки не хватило подходящих пикселей. Измените область или ослабьте коррекцию.", [
                        [("Баланс белого", "white_balance", ctx, None)], self._color_back(ctx),
                    ], options
                lab, prefix = estimate.lab, ("Примерный цвет по фотографии. Это не измерение краски.\n"
                                              f"Баланс белого: красный {red}%, синий {blue}%.\n")
                swatch = srgb_to_hex(estimate.srgb)
                if kind == "estimate":
                    return prefix, [[("Подобрать близкие цвета", "catalog", ctx, None, "official"),
                                     ("Баланс белого", "white_balance", ctx, None)], self._color_back(ctx)], {"photo": encode_png(Image.new("RGB", (420, 200), swatch))}
            else:
                lab, prefix = resolve_color("hex", value).effective_lab, ""
            matches = search_catalog(db, lab, mode=mode, limit=5)
            heading = "Демонстрационные оттенки (не реальные краски)" if mode == "demo" else "Официальный каталог"
            lines = [f"{DEMO_NAMES.get(row.name, row.name) if mode == 'demo' else row.name} · ΔE00 {row.delta_e00:.2f}" for row in matches]
            if not lines:
                lines = ["Нет опубликованных сопоставимых оттенков."]
            return prefix + heading + "\n" + "\n".join(lines) + "\n\n" + _DISCLAIMER, [
                [("Официальные" if mode == "demo" else "Показать демо", "catalog", ctx, value, "official" if mode == "demo" else "demo")], self._color_back(ctx),
            ], options
        raise ValueError("Unknown Telegram screen")

    @staticmethod
    def _require(row):
        if row is None:
            raise media.MediaError("Missing resource")
        return row

    def _brush_rows(self, owner, project, revision, surface=None, version=0):
        launch = public_miniapp_url(self.settings, revision=revision, surface=surface)
        if launch is not None:
            return [[("Рисовать в ColorReality", "web_app", launch)]]
        link = brush_url(self.settings, owner, revision, surface, version)
        if link is not None:
            return [[("Рисовать по фото", "open_url", link)]]
        args = (project, revision) if surface is None else (project, revision, surface, version)
        return [[("Рисовать по фото", "brush_info", *args)]]

    @staticmethod
    def _consent(db, owner):
        row = db.execute("SELECT telegram_media_consent FROM public.user_settings WHERE user_id = %s", (owner,)).fetchone()
        return bool(row and row["telegram_media_consent"])

    @staticmethod
    def _project(row):
        project = TelegramUI._require(row)["id"]
        return f"Проект: {row['name']}", [[("Добавить фото", "upload", project), ("Мои фото", "images", project, 1)],
             [("Переименовать", "ask_rename", project), ("Удалить проект", "confirm_project", project)], [("Мои проекты", "projects", 1)]], {}

    @staticmethod
    def _pages(rows, page, count, kind, *args):
        nav = []
        if page > 1:
            nav.append(("Предыдущая", kind, *args, page - 1))
        if count > 10 and page < 1000:
            nav.append(("Следующая", kind, *args, page + 1))
        if nav:
            rows.append(nav)

    def _listing(self, service, kind, args):
        project, *tail, page = args
        if kind == "images":
            entries = service.image_rows(project, page)
            back = [("К проекту", "project", project)]
            rows = [[(f"Фото · {row['created_at']:%d.%m %H:%M} · версия {row['version']} · {row['width']}×{row['height']}", "photo", project, row["id"])] for row in entries[:10]]
            title = "Фотографии проекта" if entries else "В проекте пока нет фото."
        else:
            revision = tail[0]
            back = [("К фото", "photo", project, revision)]
            if kind == "surfaces":
                entries = service.surface_rows(revision, page)
                rows = [[(f"Поверхность {(page - 1) * 10 + i + 1} · маска {row['version']}", "surface", project, revision, row["id"], row["version"])] for i, row in enumerate(entries[:10])]
                title = "Сохранённые поверхности" if entries else "Сохранённых поверхностей пока нет."
            else:
                entries = service.variant_rows(revision, page)
                rows = []
                for i, row in enumerate(entries[:10]):
                    label = f"{_label(row['hex'])} · вариант {(page - 1) * 10 + i + 1}"
                    if kind == "variants":
                        rows.append([(label, "variant", project, revision, row["id"], False)])
                    elif tail[1] != row["id"]:
                        rows.append([(label, "compare", project, revision, tail[1], row["id"])])
                title = ("Выберите второй вариант" if rows else "Других вариантов на этой странице нет.") if kind == "compare_list" else ("Сохранённые варианты" if rows else "Сохранённых вариантов пока нет.")
        self._pages(rows, page, len(entries), kind, project, *tail)
        return title, rows + [back], {}

    def _surface_screen(self, owner, project, revision, surface, version, data, title="Сохранённая поверхность"):
        ctx = project, revision, surface, version
        rows = [[("Выбрать цвет", "palette", ctx, None, 1), ("Оценить цвет по фото", "estimate", ctx, None, "official")],
                [("Добавить участок", "brush_grid", project, revision, None, surface, version, "add"),
                 ("Убрать участок", "brush_grid", project, revision, None, surface, version, "erase")],
                [("Баланс белого", "white_balance", ctx, None)]]
        if version > 1:
            rows.append([("Вернуть предыдущую маску", "restore_mask", *ctx)])
        return title, self._brush_rows(owner, project, revision, surface, version) + rows + [[("К фото", "photo", project, revision)]], {"photo": data}

    @staticmethod
    def _color_back(ctx):
        return [("К поверхности", "surface", *ctx)] if ctx else [("В меню", "menu")]

    @staticmethod
    def _draft(service, ctx, hex_value, before):
        project, revision, surface, version = ctx
        if before:
            data = service.preview(revision).data
        else:
            data = encode_png(service.draft(surface, version, resolve_color("hex", hex_value)).image)
        return ("До перекраски" if before else f"Предпросмотр: {_label(hex_value)}") + "\n" + _DISCLAIMER, [
            [("После" if before else "До", "draft", ctx, hex_value, not before), ("Сохранить вариант", "save_render", ctx, hex_value)],
            [("Выбрать другой цвет", "palette", ctx, None, 1)], [("К поверхности", "surface", *ctx)],
        ], {"photo": data}

    @staticmethod
    def _variant_screen(service, project, revision, variant, before, label=None):
        result = service.view_variant(variant, before=before)
        return (label or ("До перекраски" if before else "Сохранённый вариант")) + "\n" + _DISCLAIMER, [
            [("После" if before else "До", "variant", project, revision, variant, not before), ("Сравнить с другим", "compare_list", project, revision, variant, 1)],
            [("Удалить вариант", "confirm_variant", project, revision, variant)], [("К вариантам", "variants", project, revision, 1)],
        ], {"photo": result.data}

    def receive(self, bot, user, project, message):
        with connect_database(self.settings) as db:
            owner = projects.telegram_owner(db, user)
            self._require(projects.get(db, owner, project))
            if not self._consent(db, owner):
                self._send(bot, user, _PRIVACY, [[("Согласен, загрузить фото", "consent", project)]])
                return
        document = message.get("document")
        if document:
            attachment, mime = document, document.get("mime_type")
        else:
            attachment, mime = max(message["photo"], key=lambda row: row["width"] * row["height"]), "image/jpeg"
        limit = 20 * 1024**2
        if (attachment.get("file_size") or 0) > limit or not self.budget.take(user):
            self._error(bot, user, "Максимум 20 МБ на фото. При частых загрузках подождите минуту.", ("receive", project))
            return
        data = bot.download(attachment["file_id"], limit)
        with connect_database(self.settings) as db:
            service = ProjectMedia(db, self.settings.blob_root, owner)
            revision = service.upload(project, message["message_id"], data, mime).resource_id
            _, rows, options = self._screen(db, owner, "photo", (project, revision))
        self._send(bot, user, "Фото сохранено. Выберите следующее действие.", rows, **options)
