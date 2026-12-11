(() => {
    "use strict";

    const $ = id => document.getElementById(id);
    const click = (id, fn) => $(id).addEventListener("click", fn);
    const submit = (id, fn) => $(id).addEventListener("submit", event => {
        event.preventDefault();
        fn();
    });
    const pressed = (id, on) => $(id).setAttribute("aria-pressed", String(on));
    const text = (id, value) => { $(id).textContent = value; };
    const apiBase = new URL("./api/", location.href);
    const telegram = window.Telegram?.WebApp;
    const screens = ["start", "consent", "projects", "project", "editor", "favorites"];
    const steps = ["mask", "color", "variants"];
    const tools = ["brush", "eraser", "auto", "pick", "pan"];
    const uploadTypes = new Set(["image/jpeg", "image/png", "image/heic", "image/heif"]);
    const oneMiB = 1024 * 1024;
    const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const initialHex = "#97A88C";
    const finishNames = new Map([["matte", "Матовый"], ["satin", "Сатиновый"], ["gloss", "Глянцевый"]]);
    const lightingNames = new Map([["views", "По ракурсам"], ["iid", "Анализ освещения"], ["simulation", "Симуляция глянца"]]);
    const photoRoles = [["photo-file", "main", "основное фото"], ["photo-views", "view"], ["photo-light", "light", "кадр со светом"]];
    const referenceFields = ["reference-first", "reference-second"];
    const variantLabel = item => [hexOf(item.hex) || "Сохранённый цвет", finishNames.get(item.finish), lightingNames.get(item.lighting)].filter(Boolean).join(" · ");
    const dateFormat = new Intl.DateTimeFormat("ru-RU", {day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"});
    const decimalFormat = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
    const demoNames = new Map([
        ["Synthetic Blue", "Демонстрационный синий"],
        ["Synthetic Sand", "Демонстрационный песочный"],
        ["Synthetic Green", "Демонстрационный зелёный"],
        ["Synthetic Clay", "Демонстрационный терракотовый"],
    ]);
    const warnings = new Map([
        ["assumed_srgb", "В файле нет подтверждённого профиля цвета. Использован sRGB."],
        ["hdr_gain_map_ignored", "Для предпросмотра использована обычная версия снимка без усиления HDR."],
        ["low_luminance_reference", "Очень тёмные области могут давать неточный замер цвета."],
    ]);
    const errors = new Map([
        ["invalid_session", "Сессия истекла или не подтверждена. Откройте приложение из Telegram заново."],
        ["consent_required", "Сначала подтвердите согласие на хранение фотографий."],
        ["not_found", "Объект не найден или уже удалён."],
        ["mask_changed", "Выделение уже изменилось. Ваши правки не потеряны."],
        ["storage_unavailable", "Не удалось записать данные. Возможно, достигнут лимит хранения."],
        ["favorites_full", "Избранное заполнено. Удалите оттенок, чтобы добавить новый."],
        ["too_large", "Файл слишком большой. Выберите фото до 20 МиБ или упростите выделение."],
        ["unsupported_media", "Не удалось открыть этот формат. Выберите JPEG, PNG или HEIC/HEIF (не видео)."],
        ["unsupported_image_type", "Выберите JPEG, PNG или HEIC/HEIF (не видео)."],
        ["image_sequence", "Нужна фотография без анимации или серии кадров."],
        ["image_dimensions_exceeded", "Слишком большое разрешение. Уменьшите фото и попробуйте ещё раз."],
        ["unsupported_bit_depth", "Выберите фото в обычном диапазоне (SDR) или экспортируйте в JPEG."],
        ["unsupported_hdr", "Не удалось загрузить HDR-снимок. Экспортируйте его в обычный JPEG (SDR)."],
        ["unsupported_profile", "Не удалось загрузить фото с этим цветовым профилем. Экспортируйте его в JPEG (sRGB)."],
        ["upload_interrupted", "Передача фото прервалась. Повторите загрузку."],
        ["transparent_image", "Для фото нужен непрозрачный фон. Сохраните его как JPEG или непрозрачный PNG."],
        ["invalid_image", "Фото повреждено или не читается. Выберите другой файл."],
        ["invalid_mask", "Не удалось прочитать выделение для этой версии фото."],
        ["mask_size_mismatch", "Размер маски не совпадает с размером этой версии фото."],
        ["empty_mask", "Маска пуста. Выделите хотя бы часть фотографии."],
        ["invalid_input", "Не удалось применить параметры. Проверьте введённые значения."],
        ["busy", "Сервис занят. Сделайте паузу и повторите действие."],
        ["smart_unavailable", "Умное выделение временно недоступно. Попробуйте выделение по контуру или кисть."],
        ["smart_empty", "Модель не нашла поверхность. Добавьте точку внутри объекта или используйте кисть."],
        ["lighting_unavailable", "Учёт освещения недоступен. Попробуйте другой режим или выберите «Обычный»."],
        ["lighting_alignment_failed", "Не удалось совместить ракурсы. Попробуйте снимок той же стены с небольшим смещением, при том же свете и с теми же заметными деталями. Для гладкой стены можно выбрать «Анализ освещения» без ракурсов, если он доступен, или «Обычный»."],
        ["lighting_reconstruction_failed", "Не удалось оценить освещение. Попробуйте «По ракурсам» с дополнительным фото или выберите «Обычный»."],
        ["lighting_invalid_references", "Не удалось использовать выбранные ракурсы. Замените или уберите их."],
        ["lighting_preview_expired", "Предпросмотр устарел. Запустите его снова, чтобы сохранить вариант."],
        ["lighting_preview_changed", "Данные предпросмотра изменились. Проверьте выделение и ракурсы, затем повторите предпросмотр."],
        ["insufficient_samples", "Слишком мало подходящих пикселей. Выделите более крупный участок без бликов."],
        ["service_unavailable", "Сервис временно недоступен. Повторите действие позже."],
    ]);
    const newPage = () => ({items: [], number: 0, more: false});
    const projects = newPage();
    const favorites = newPage();
    let accessToken = "", workspace, project, editor, screen = "start";
    let busy = false, linkChecked = false, feedbackKind, feedbackTimer;
    let selectionController;
    let nativeBack, nativeConfirmation, nativeSwipes;

    const board = new window.MiniAppCanvas($("canvas-viewport"), $("mask-canvas"), {
        change: maskEdited,
        gesture: updateEditorControls,
        point: pointOnPhoto,
        zoom: zoomChanged,
    });

    class UserError extends Error {}
    class ApiError extends Error {
        constructor(status, code) {
            super();
            this.status = status;
            this.code = code;
        }
    }

    function explanation(error) {
        if (error instanceof UserError) return error.message;
        if (error instanceof ApiError) {
            if (errors.has(error.code)) return errors.get(error.code);
            switch (error.status) {
                case 401: return errors.get("invalid_session");
                case 403: return "Нет доступа к этому действию.";
                case 404: return errors.get("not_found");
                case 409: return "Данные уже изменились или достигнут лимит. Проверьте текущие данные.";
                case 413: return errors.get("too_large");
                case 415: return errors.get("unsupported_media");
                case 422: return errors.get("invalid_input");
                case 429: return errors.get("busy");
                case 503: return errors.get("service_unavailable");
            }
        }
        return "Не удалось выполнить действие. Попробуйте ещё раз.";
    }

    async function api(path, {method = "GET", json, body, contentType, responseType = "json", withHeaders = false, deadline = 35000, session = false, cancel} = {}) {
        const token = accessToken;
        if (!session && !token) throw new ApiError(401, "invalid_session");
        const headers = {Accept: responseType === "blob" ? "image/png, application/octet-stream" : "application/json"};
        if (!session) headers.Authorization = `Bearer ${token}`;
        if (json !== undefined) {
            body = JSON.stringify(json);
            contentType = "application/json";
        }
        if (contentType) headers["Content-Type"] = contentType;
        const controller = new AbortController();
        const onCancel = () => controller.abort();
        cancel?.addEventListener("abort", onCancel, {once: true});
        if (cancel?.aborted) onCancel();
        const timer = setTimeout(() => controller.abort(), deadline);
        try {
            const response = await fetch(new URL(path, apiBase), {
                method, headers, body, signal: controller.signal,
                credentials: "omit", cache: "no-store", redirect: "error", mode: "same-origin",
            });
            if (!response.ok) {
                if (response.status === 401 && !session && token === accessToken) accessToken = "";
                const data = await response.json().catch(() => null);
                throw new ApiError(response.status, data?.code);
            }
            if (response.status === 204 || responseType === "none") return null;
            if (responseType !== "blob") return await response.json();
            const blob = await response.blob();
            return withHeaders ? {blob, headers: response.headers} : blob;
        } catch (error) {
            if (controller.signal.aborted) throw new UserError("Сервер отвечает слишком долго. Проверьте результат перед повтором.");
            if (error instanceof TypeError) throw new UserError("Не удалось связаться с сервером. Проверьте подключение.");
            throw error;
        } finally {
            clearTimeout(timer);
            cancel?.removeEventListener("abort", onCancel);
        }
    }

    const photoPath = id => `photos/${encodeURIComponent(id)}`;
    const editorPath = () => photoPath(editor.photo.id);
    const projectPath = id => `projects/${encodeURIComponent(id)}`;
    const surfacePath = id => `${editorPath()}/surfaces/${encodeURIComponent(id)}`;
    const maskPath = id => `${surfacePath(id)}/mask`;
    const variantPath = id => `variants/${encodeURIComponent(id)}`;

    function hexOf(input) {
        const normalized = typeof input === "string" ? input.trim() : "";
        return /^#?[0-9a-f]{6}$/i.test(normalized) ? `#${normalized.replace(/^#/, "").toUpperCase()}` : null;
    }

    function requireHex(input) {
        const hex = hexOf(input);
        if (!hex) throw new UserError("Введите шесть шестнадцатеричных знаков, например #97A88C.");
        return hex;
    }

    function newUUID() {
        if (crypto.randomUUID) return crypto.randomUUID();
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        bytes[6] = (bytes[6] & 15) | 64;
        bytes[8] = (bytes[8] & 63) | 128;
        const hex = Array.from(bytes, value => value.toString(16).padStart(2, "0")).join("");
        return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
    }

    function dateLabel(value) {
        const date = new Date(value || NaN);
        return Number.isNaN(date.getTime()) ? "" : dateFormat.format(date);
    }

    function allow(id, enabled) {
        const control = $(id);
        control.dataset.unavailable = String(!enabled);
        control.disabled = busy || !enabled;
    }

    function notify(message, kind = "success") {
        clearTimeout(feedbackTimer);
        feedbackKind = message ? kind : null;
        const box = $("feedback");
        box.dataset.kind = message ? kind : "none";
        text("feedback-text", message);
        $("feedback-close").hidden = !message || kind === "loading";
        $("reconnect").hidden = kind !== "error" || !!accessToken || !workspace || !telegram?.initData;
        if (message && kind === "success") feedbackTimer = setTimeout(() => notify(""), 4800);
    }

    function syncBusy() {
        for (const node of document.querySelectorAll("main button, main input, main select, .topbar button, #reconnect")) {
            node.disabled = busy || node.dataset.unavailable === "true";
        }
        board.setLocked(busy);
        $("screen-editor").setAttribute("aria-busy", String(screen === "editor" && busy));
    }

    async function action(message, work) {
        if (busy || board.interacting) return;
        const focused = document.activeElement;
        busy = true;
        syncBusy();
        notify(message, "loading");
        try {
            const result = await work();
            if (result) notify(result);
            else if (feedbackKind === "loading") notify("");
        } catch (error) {
            notify(explanation(error), "error");
        } finally {
            busy = false;
            syncBusy();
            updateEditorControls();
            if (document.activeElement === document.body && focused?.tagName === "BUTTON" && focused.isConnected && !focused.disabled && !focused.closest("[hidden]")) {
                focused.focus({preventScroll: true});
            }
        }
    }

    function telegramCall(name, ...args) {
        try { telegram?.[name]?.(...args); } catch { /* Optional client feature */ }
    }

    function syncTelegram() {
        const canGoBack = ["project", "editor", "favorites"].includes(screen);
        $("back-button").hidden = !canGoBack;
        $("open-favorites").hidden = screen !== "projects";
        if (nativeBack !== canGoBack) {
            nativeBack = canGoBack;
            try {
                if (!telegram?.isVersionAtLeast || telegram.isVersionAtLeast("6.1")) telegram?.BackButton?.[canGoBack ? "show" : "hide"]?.();
            } catch { /* The in-app button stays available */ }
        }
        const dirty = screen === "editor" && maskDirty();
        if (nativeConfirmation !== dirty) {
            nativeConfirmation = dirty;
            telegramCall(dirty ? "enableClosingConfirmation" : "disableClosingConfirmation");
        }
        const allowSwipes = screen !== "editor";
        if (nativeSwipes !== allowSwipes) {
            nativeSwipes = allowSwipes;
            if (!telegram?.isVersionAtLeast || telegram.isVersionAtLeast("7.7")) {
                telegramCall(allowSwipes ? "enableVerticalSwipes" : "disableVerticalSwipes");
            }
        }
    }

    function show(name) {
        const changed = name !== screen;
        screen = name;
        for (const view of screens) $(`screen-${view}`).hidden = view !== name;
        if (changed) {
            window.scrollTo(0, 0);
            $(`${name}-title`).focus({preventScroll: true});
        }
        syncTelegram();
    }

    async function authenticate() {
        const data = telegram?.initData;
        if (typeof data !== "string" || !data) throw new UserError("Откройте ColorReality из Telegram, чтобы войти в рабочее пространство.");
        const session = await api("session", {method: "POST", body: data, contentType: "text/plain", session: true});
        if (typeof session?.access_token !== "string" || !session.access_token) throw new ApiError(401, "invalid_session");
        accessToken = session.access_token;
    }

    function start() {
        action("", async () => {
            text("start-title", "Подключаемся");
            text("start-message", "Проверяем вход через Telegram…");
            $("retry-session").hidden = true;
            try {
                await authenticate();
                workspace = await api("workspace");
            } catch (error) {
                text("start-title", "Не удалось войти");
                text("start-message", explanation(error));
                $("retry-session").hidden = !telegram?.initData;
                return;
            }
            if (workspace.consent) await enterWorkspace();
            else show("consent");
        });
    }

    async function nextPage(list, path, reset = false) {
        const number = reset ? 1 : list.number + 1;
        const result = await api(`${path}?page=${number}`);
        const byId = new Map((reset ? [] : list.items).map(item => [item.id, item]));
        for (const item of result.items) byId.set(item.id, item);
        list.items = [...byId.values()];
        list.number = number;
        list.more = !!result.more;
    }

    function insertFirst(list, item) {
        list.items = [item, ...list.items.filter(existing => existing.id !== item.id)];
    }

    function pageControls(prefix, list, firstLabel, moreLabel) {
        $(`${prefix}-empty`).hidden = !list.number || list.items.length > 0;
        $(`${prefix}-more`).hidden = list.number > 0 && !list.more;
        text(`${prefix}-more`, list.number ? moreLabel : firstLabel);
    }

    function make(tag, className, label) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (label) node.textContent = label;
        return node;
    }

    function button(label, className, handler) {
        const node = make("button", className, label);
        node.type = "button";
        node.disabled = busy;
        node.addEventListener("click", handler);
        return node;
    }

    function colorDot(hex) {
        const node = make("span", hex ? "swatch-dot" : "item-glyph");
        node.setAttribute("aria-hidden", "true");
        const safe = hexOf(hex);
        if (safe) node.style.backgroundColor = safe;
        return node;
    }

    function listItem(title, detail, handler, hex, current = false) {
        const line = make("li", "item");
        const open = button("", "item-open", handler);
        const copy = make("span", "item-copy");
        copy.append(make("span", "", title));
        if (detail) copy.append(make("span", "item-meta", detail));
        const arrow = make("span", "item-arrow", "›");
        arrow.setAttribute("aria-hidden", "true");
        open.append(colorDot(hex), copy, arrow);
        if (current) open.setAttribute("aria-current", "true");
        line.append(open);
        return [line, open];
    }

    function renderProjects() {
        $("projects-list").replaceChildren(...projects.items.map(item => {
            const [line, open] = listItem(item.name, "", () => action("Открываем проект…", async () => {
                const full = await api(projectPath(item.id));
                mountProject(full);
                await loadPhotos();
            }));
            open.dataset.projectId = item.id;
            return line;
        }));
        pageControls("projects", projects, "Загрузить проекты", "Показать ещё проекты");
    }

    async function loadProjects(reset = false) {
        await nextPage(projects, "projects", reset);
        renderProjects();
    }

    async function enterWorkspace() {
        show("projects");
        renderProjects();
        const link = new URLSearchParams(location.search);
        const revision = !linkChecked && link.get("photo");
        const surface = link.get("surface");
        linkChecked = true;
        if (revision && uuidPattern.test(revision)) {
            try {
                const info = await api(photoPath(revision));
                const parent = await api(projectPath(info.project_id));
                mountProject(parent);
                await openEditor(info.id, info, uuidPattern.test(surface || "") ? surface : null);
                return;
            } catch (error) {
                show("projects");
                project = null;
                clearUpload();
                notify(`Не удалось открыть фото по ссылке. ${explanation(error)}`, "error");
            }
        }
        if (!projects.number) await loadProjects();
    }

    function mountProject(item) {
        project = {item, photos: newPage(), upload: null};
        $("project-settings").open = false;
        clearUpload();
        text("project-title", item.name);
        $("project-rename").value = item.name;
        renderPhotos();
        show("project");
    }

    function photoVersion(photo) { return `Версия ${photo.version} · ${photo.width} × ${photo.height}`; }
    const photoTitle = photo => photo.localName || `Фото · ${photo.id.slice(0, 8).toUpperCase()}`;
    const photoDetail = photo => [photoVersion(photo), dateLabel(photo.created_at)].filter(Boolean).join(" · ");

    function renderPhotos() {
        if (!project) return;
        $("photos-list").replaceChildren(...project.photos.items.map(photo => {
            const [line, open] = listItem(photoTitle(photo), photoDetail(photo),
                () => action("Открываем фото…", () => openEditor(photo.id)));
            open.dataset.photoId = photo.id;
            return line;
        }));
        pageControls("photos", project.photos, "Загрузить фото проекта", "Показать ещё фото");
    }

    async function loadPhotos(reset = false) {
        await nextPage(project.photos, `${projectPath(project.item.id)}/photos`, reset);
        renderPhotos();
    }

    async function back() {
        if ($("decision").open) { $("decision").close("cancel"); return; }
        if (selectionController) { selectionController.abort(); return; }
        if (busy || board.interacting) return;
        notify("");
        if (screen === "editor") {
            if (!await mayDiscard()) return;
            disposeEditor();
            renderPhotos();
            show("project");
            if (!project.photos.number) action("Загружаем фото проекта…", () => loadPhotos());
        } else if (screen === "project" || screen === "favorites") {
            project = null;
            clearUpload();
            renderProjects();
            show("projects");
            if (!projects.number) action("Загружаем проекты…", () => loadProjects());
        }
    }

    click("retry-session", start);
    click("reconnect", () => action("Проверяем вход через Telegram…", async () => {
        await authenticate();
        return "Вход восстановлен. Повторите действие.";
    }));
    click("feedback-close", () => notify(""));
    click("back-button", back);
    click("consent-accept", () => action("Подтверждаем согласие…", async () => {
        await api("consent", {method: "POST", responseType: "none"});
        workspace.consent = true;
        await enterWorkspace();
    }));
    click("projects-more", () => action("Загружаем проекты…", () => loadProjects()));
    click("photos-more", () => action("Загружаем фото проекта…", () => loadPhotos()));
    submit("project-create-form", () => action("Создаём проект…", async () => {
        const name = $("project-name").value.trim();
        if (!name) throw new UserError("Укажите название проекта.");
        const item = await api("projects", {method: "POST", json: {name}});
        insertFirst(projects, item);
        $("project-name").value = "";
        mountProject(item);
        project.photos.number = 1;
        renderPhotos();
    }));
    submit("project-rename-form", () => action("Сохраняем название…", async () => {
        const name = $("project-rename").value.trim();
        if (!name) throw new UserError("Укажите название проекта.");
        const item = await api(projectPath(project.item.id), {method: "PATCH", json: {name}});
        project.item = item;
        projects.items = projects.items.map(old => old.id === item.id ? item : old);
        text("project-title", item.name);
        $("project-rename").value = item.name;
        return "Название изменено.";
    }));
    click("project-delete", async () => {
        if (!await decide("Удалить проект вместе со всеми его фотографиями, выделениями и вариантами?", "Удалить проект")) return;
        action("Удаляем проект…", async () => {
            const id = project.item.id;
            await api(projectPath(id), {method: "DELETE", responseType: "none"});
            projects.items = projects.items.filter(item => item.id !== id);
            project = null;
            clearUpload();
            renderProjects();
            show("projects");
            await loadProjects(true);
            return "Проект удалён.";
        });
    });
    function updateUpload() {
        const upload = project?.upload;
        const entries = upload?.entries || [];
        for (const entry of entries) {
            const message = entry.error || entry.state;
            if (entry.status.textContent !== message) entry.status.textContent = message;
            entry.status.dataset.error = String(!!entry.error);
        }
        text("photo-upload", entries.some(entry => entry.file && entry.error) ? "Повторить загрузку" : "Загрузить фото");
        allow("photo-upload", !!(upload?.main?.file || upload?.main?.photo) && entries.some(entry => !!entry.file));
        $("photo-continue").hidden = !entries.some(entry => entry.photo);
        allow("photo-continue", !!upload?.main?.photo);
    }

    function clearUpload() {
        if (project) project.upload = null;
        for (const [id] of photoRoles) $(id).value = "";
        renderUpload();
    }

    const uploadPreviews = new Set();
    for (const [id] of photoRoles) click(`${id}-pick`, () => $(id).click());
    for (const [id, role] of photoRoles) $(id).addEventListener("change", event => {
        const selected = [...event.target.files];
        if (!selected.length) return;
        const upload = project.upload || {entries: [], main: null};
        if (role === "view" && upload.entries.filter(entry => entry.role === role).length + selected.length > 2) {
            notify("Можно добавить до двух боковых ракурсов. Уберите лишние снимки из списка.", "error");
            return;
        }
        if (role !== "view") upload.entries = upload.entries.filter(entry => entry.role !== role);
        const additions = selected.map(file => {
            const error = !file.size ? "Выбран пустой файл." : file.size > 20 * oneMiB ? "Фото больше 20 МиБ. Выберите меньший файл." : "";
            const preview = error ? null : URL.createObjectURL(file);
            if (preview) uploadPreviews.add(preview);
            return {role, name: file.name, file: error ? null : file, preview, key: error ? null : newUUID(), state: "Готово к загрузке", error};
        });
        upload.entries.push(...additions);
        if (role === "main") upload.main = additions[0];
        project.upload = upload;
        renderUpload();
        const last = upload.entries.at(-1);
        if (selected.length === 1 && last.error) notify(last.error, "error");
        else notify("");
    });

    function renderUpload() {
        const upload = project?.upload;
        const entries = upload?.entries || [];
        const activePreviews = new Set(entries.map(entry => entry.preview));
        for (const url of uploadPreviews) if (!activePreviews.has(url)) {
            URL.revokeObjectURL(url);
            uploadPreviews.delete(url);
        }
        const rows = entries.map((entry, i) => {
            const row = make("li", "item");
            const label = make("div", "item-static upload-entry");
            const copy = make("span", "item-copy");
            entry.status = make("span", "item-meta");
            entry.status.id = `upload-status-${i}`;
            entry.status.setAttribute("aria-live", "polite");
            if (entry.preview) {
                const img = make("img", "upload-thumb");
                img.alt = "";
                img.addEventListener("error", () => { img.hidden = true; }, {once: true});
                img.src = entry.preview;
                label.append(img);
            }
            copy.append(make("span", "", entry.name), entry.status);
            label.append(copy);
            row.append(label);
            const remove = make("button", "quiet", entry.photo ? "Убрать из набора" : "Убрать");
            remove.type = "button";
            remove.disabled = busy;
            remove.setAttribute("aria-label", `Убрать из набора: ${entry.name}`);
            remove.addEventListener("click", () => {
                upload.entries.splice(upload.entries.indexOf(entry), 1);
                $(photoRoles.find(([, role]) => role === entry.role)[0]).value = "";
                if (upload.main === entry) upload.main = null;
                if (upload.entries.length) renderUpload();
                else clearUpload();
            });
            row.append(remove);
            return {row, role: entry.role};
        });
        for (const [id, role, name] of photoRoles) {
            const group = rows.filter(item => item.role === role);
            $(`${id}-list`).replaceChildren(...group.map(item => item.row));
            if (role !== "view") text(`${id}-pick`, `${group.length ? "Заменить" : "Выбрать"} ${name}`);
            $(`${id}-pick`).hidden = role === "view" && group.length >= 2;
        }
        updateUpload();
    }

    async function convertUpload(entry) {
        const canvas = document.createElement("canvas");
        let image, blob;
        try {
            image = await window.MiniAppCanvas.decode(entry.file);
            const width = image.naturalWidth || image.width, height = image.naturalHeight || image.height;
            const scale = Math.min(1, 2048 / Math.max(width, height));
            canvas.width = Math.max(1, Math.round(width * scale));
            canvas.height = Math.max(1, Math.round(height * scale));
            const context = canvas.getContext("2d", {alpha: false, colorSpace: "srgb"});
            context.fillStyle = "white";
            context.fillRect(0, 0, canvas.width, canvas.height);
            context.drawImage(image, 0, 0, canvas.width, canvas.height);
            blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.94));
            if (blob?.type !== "image/jpeg" || !blob.size || blob.size > 20 * oneMiB) throw new Error();
        } catch {
            throw new UserError("На этом устройстве не удалось преобразовать фото. Экспортируйте его в обычный JPEG (sRGB) в галерее или фоторедакторе.");
        } finally {
            image?.close?.();
            canvas.width = canvas.height = 0;
        }
        entry.preview = URL.createObjectURL(blob);
        uploadPreviews.add(entry.preview);
        entry.file = blob;
        entry.name = `${entry.name.replace(/\.[^.]+$/, "")}-sRGB.jpg`;
        entry.key = newUUID();
        entry.error = "";
        entry.converted = true;
        entry.state = "Загружается копия sRGB…";
        renderUpload();
    }

    async function uploadPhoto(entry) {
        const type = entry.file.type.toLowerCase();
        return api(`${projectPath(project.item.id)}/photos?upload_id=${entry.key}`, {
            method: "POST", body: entry.file, contentType: uploadTypes.has(type) ? type : "application/octet-stream", deadline: 125000,
        });
    }

    async function openUploaded() {
        const {main, entries} = project.upload;
        const photo = main?.photo;
        if (!photo) return;
        const references = entries.filter(entry => entry.role === "view" && entry.photo).map(entry => entry.photo);
        const lightPhoto = entries.find(entry => entry.role === "light")?.photo;
        try {
            await openEditor(photo.id, photo, null, references, lightPhoto);
            clearUpload();
        } catch (error) {
            notify(`Фото загружено. ${explanation(error)}`, "error");
        }
    }

    submit("photo-upload-form", () => action("Загружаем фото…", async () => {
        const upload = project.upload;
        if (!upload) return;
        for (const entry of [upload.main, ...upload.entries.filter(item => item !== upload.main)].filter(item => item?.file)) {
            entry.state = entry.converted ? "Загружается копия sRGB…" : "Загружается…";
            entry.error = "";
            updateUpload();
            try {
                let photo;
                try {
                    photo = await uploadPhoto(entry);
                } catch (error) {
                    if (entry.converted || !(error instanceof ApiError) || error.status !== 422 ||
                        !["unsupported_profile", "unsupported_hdr"].includes(error.code)) throw error;
                    entry.state = "Готовим копию JPEG (sRGB)…";
                    updateUpload();
                    await convertUpload(entry);
                    photo = await uploadPhoto(entry);
                }
                entry.photo = {...photo, localName: entry.name};
                entry.file = null;
                entry.state = entry.converted ? "Загружена копия sRGB" : "Загружено";
                insertFirst(project.photos, entry.photo);
            } catch (error) {
                entry.error = error instanceof ApiError && (error.code === "invalid_input" || (!error.code && error.status === 422))
                    ? "Сервер не принял запрос на загрузку фото. Закройте и заново откройте Mini App перед повтором."
                    : explanation(error);
                if (error.status === 401 || entry === upload.main) break;
            } finally {
                updateUpload();
            }
        }
        renderPhotos();
        if (upload.entries.every(entry => entry.photo)) {
            await openUploaded();
            if (feedbackKind !== "error" && upload.entries.some(entry => entry.converted)) {
                notify("Фото с неподдерживаемым профилем загружены как копии JPEG (sRGB). Оттенки могут немного отличаться.");
            }
        }
        else if (!accessToken) notify(errors.get("invalid_session"), "error");
        else if (upload.entries.length === 1) notify(upload.entries[0].error, "error");
        else if (upload.entries.some(entry => entry.photo)) {
            notify(upload.main?.photo ? "Не все фото загрузились. Повторите загрузку или откройте основное." :
                "Повторите загрузку основного фото.", "error");
        } else notify(upload.main?.error || "Фото не загрузились. Проверьте сообщения рядом с файлами.", "error");
    }));
    click("photo-continue", () => action("Открываем фото…", openUploaded));

    function decide(message, label) {
        const dialog = $("decision");
        if (!dialog.showModal) return new Promise(resolve => {
            try {
                if (telegram?.showConfirm && (!telegram.isVersionAtLeast || telegram.isVersionAtLeast("6.2"))) {
                    telegram.showConfirm(message, resolve);
                    return;
                }
            } catch { /* Browser dialog fallback */ }
            resolve(window.confirm(message));
        });
        if (dialog.open) return Promise.resolve(false);
        text("decision-message", message);
        text("decision-approve", label);
        dialog.returnValue = "cancel";
        dialog.showModal();
        return new Promise(resolve => dialog.addEventListener("close", () => resolve(dialog.returnValue === "approve"), {once: true}));
    }

    click("decision-cancel", () => $("decision").close("cancel"));
    click("decision-approve", () => $("decision").close("approve"));

    async function decodeRaster(blob, photo, label = "фото") {
        let image;
        try {
            image = await window.MiniAppCanvas.decode(blob);
            if (image.width !== photo.width || image.height !== photo.height) throw new Error();
            return image;
        } catch {
            image?.close?.();
            throw new UserError(`Не удалось открыть изображение: ${label}.`);
        }
    }

    function isReference(photo, main) {
        // Without both image IDs, a different revision ID may still be the same photo.
        return photo.id !== main.id && !!main.image_id && !!photo.image_id && photo.image_id !== main.image_id;
    }

    async function openEditor(id, info = null, selectedSurface = null, initialReferences = [], initialLight = null) {
        const [photo, raw] = await Promise.all([info || api(photoPath(id)), api(`${photoPath(id)}/raster`, {responseType: "blob"})]);
        const image = await decodeRaster(raw, photo);
        if (editor) disposeEditor();
        try { board.open(image); } catch {
            image.close?.();
            throw new UserError("В этом браузере недоступен редактор фото.");
        }
        const refs = initialReferences.filter(item => isReference(item, photo));
        const viewsAvailable = workspace.light_views !== false;
        editor = {
            photo, surfaces: newPage(), variants: newPage(), surface: null, savedEdit: board.editId,
            step: "mask", tool: "brush", points: [], label: 1, auto: "edges",
            preview: null, viewing: null, comparison: null, showOriginal: false, draft: null, conflict: null,
            lighting: viewsAvailable && initialLight && isReference(initialLight, photo) ? "simulation" : viewsAvailable && refs.length ? "views" : "standard",
            references: [refs[0] || null, refs[1] || null], lightPhoto: initialLight, lightPoint: null, lightImage: null,
            glare: null, finishPreviews: null,
            estimate: null, pointEstimate: null, sample: null, corners: [], favoritesVisible: false,
        };
        text("editor-project", project.item.name);
        text("editor-meta", photoVersion(photo));
        $("auto-mode").value = "edges";
        $("auto-smart").disabled = !workspace.smart_mask;
        text("auto-smart", workspace.smart_mask ? "Умное выделение" : "Умное выделение (недоступно)");
        $("fill-holes").checked = false;
        $("brush-size").value = board.brushSize = 30;
        $("target-hex").value = initialHex;
        $("target-hex").setAttribute("aria-invalid", "false");
        $("color-picker").value = initialHex.toLowerCase();
        $("paint-finish").value = "matte";
        $("lighting-views").hidden = $("lighting-views").disabled = !viewsAvailable;
        $("lighting-iid").hidden = $("lighting-iid").disabled = workspace.light_model !== true;
        $("lighting-simulation").hidden = $("lighting-simulation").disabled = !viewsAvailable;
        $("lighting-mode").value = editor.lighting;
        for (const [id, value] of [["glare-x", 500], ["glare-y", 500], ["glare-width", 100], ["glare-strength", 100]]) $(id).value = value;
        renderReferences();
        if (editor.lighting === "simulation") {
            try { await loadLightPhoto(); } catch (error) { notify(explanation(error), "error"); }
        }
        $("photo-settings").open = $("color-details").open = false;
        $("photo-rotation").value = "90";
        $("mask-file").value = "";
        $("catalog-mode").value = "official";
        $("catalog-source").value = "target";
        $("compare-first").replaceChildren();
        $("compare-second").replaceChildren();
        $("photo-warnings").replaceChildren(...(photo.warnings || []).map(code => make("li", "", warnings.get(code) || "Перед покупкой оттенка проверьте цвет на физическом выкрасе.")));
        $("photo-warnings").hidden = !photo.warnings?.length;
        setWhiteBalance(photo.white_balance);
        renderSurfaces();
        renderVariants();
        renderPalette();
        renderFavoriteChips();
        renderEstimate();
        clearCatalog();
        show("editor");
        syncEditorView();
        board.layout();
        try {
            await loadSurfaces();
            const match = selectedSurface ? await api(surfacePath(selectedSurface)) : editor.surfaces.items[0];
            if (match) {
                if (!editor.surfaces.items.some(item => item.id === match.id)) insertFirst(editor.surfaces, match);
                await loadSurface(match);
            }
        } catch (error) {
            notify(`Фото открыто. ${explanation(error)}`, "error");
        }
    }

    function disposeEditor() {
        board.close();
        clearPreview();
        editor.lightImage?.close?.();
        editor.viewing?.image.close?.();
        editor.comparison?.first.image.close?.();
        editor.comparison?.second.image.close?.();
        for (const id of referenceFields) $(id).replaceChildren();
        editor = null;
    }

    const maskDirty = () => !!editor && editor.savedEdit !== board.editId;
    const maskReady = () => !!editor?.surface && !maskDirty() && !editor.conflict;
    const mayDiscard = () => !maskDirty() || decide("Несохранённое выделение будет потеряно. Продолжить?", "Продолжить без сохранения");

    function cropRectangle() {
        if (editor.corners.length !== 2) return null;
        const [a, b] = editor.corners;
        return [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(a.x - b.x) + 1, Math.abs(a.y - b.y) + 1];
    }

    function syncEditorView() {
        const {step, tool, points, preview, viewing, showOriginal, comparison} = editor;
        for (const stage of steps) {
            pressed(`editor-${stage}`, stage === step);
            $(`panel-${stage}`).hidden = stage !== step;
        }

        const selected = step === "color" ? preview : step === "variants" ? viewing : null;
        $("finish-switch").hidden = !editor.finishPreviews;
        for (const finish of finishNames.keys()) pressed(`finish-${finish}`, preview?.finish === finish);
        const info = step === "color" ? preview?.lightingInfo : null;
        $("lighting-status").hidden = !info;
        const lightingStatus = info ? lightingSummary(info, preview.request.reference_ids.length) : "";
        if ($("lighting-status").textContent !== lightingStatus) text("lighting-status", lightingStatus);
        const split = step === "variants" && comparison;
        const beforeAfter = !!selected && !split;
        $("view-original").hidden = !beforeAfter;
        pressed("view-original", beforeAfter && showOriginal);
        text("view-original", showOriginal ? "Показать вариант" : "Показать оригинал");
        $("comparison-controls").hidden = !split;
        if (step === "mask") {
            if (tool === "crop") {
                board.setTool(tool, editor.corners);
                board.show({kind: "crop", rectangle: cropRectangle()});
                text("stage-label", "Рамка обрезки фото");
            } else if (tool === "pick") {
                board.setTool(tool, editor.sample ? [editor.sample] : []);
                board.show({kind: "original"});
                text("stage-label", "Коснитесь фото для оценки цвета");
            } else {
                board.setTool(tool, points);
                board.show({kind: "mask"});
                text("stage-label", "Выделение показано бирюзовым");
            }
            $("mask-canvas").setAttribute("aria-label", "Фото для выделения поверхности");
            text("canvas-help", "Стрелки перемещают курсор по фото. Пробел ставит мазок или точку. Shift уменьшает шаг.");
        } else {
            board.setTool("pan");
            $("mask-canvas").setAttribute("aria-label", "Просмотр фотографии");
            text("canvas-help", "При увеличении фото можно сдвигать стрелками. Клавиши плюс и минус меняют масштаб.");
            if (split) {
                const {first, second, ratio} = comparison;
                $("comparison-range").value = Math.round(ratio * 100);
                text("comparison-left", variantLabel(first));
                text("comparison-right", variantLabel(second));
                text("stage-label", "Сравнение двух вариантов");
                board.show({kind: "split", first: first.image, second: second.image, ratio});
            } else {
                text("stage-label", selected && !showOriginal ? `Вариант ${variantLabel(selected)}` : "Оригинал");
                board.show(selected && !showOriginal ? {kind: "view", image: selected.image} : {kind: "original"});
            }
        }
        updateEditorControls();
    }

    function updateEditorControls() {
        if (!editor) return;
        const active = !board.interacting;
        const ready = maskReady();
        const dirty = maskDirty();
        const {tool, auto, points, label, surface, conflict, preview, step} = editor;
        const smart = auto === "smart";
        const hex = hexOf($("target-hex").value);
        const first = $("compare-first").value;
        const second = $("compare-second").value;
        const stateLabel = conflict ? "Есть новая версия" : dirty ? "Не сохранено" : surface ? `Маска · версия ${surface.version}` : "Новая маска";
        if ($("mask-state").textContent !== stateLabel) text("mask-state", stateLabel);
        for (const item of tools) {
            pressed(`tool-${item}`, item === tool);
            allow(`tool-${item}`, active);
        }
        $("brush-tools").hidden = tool !== "brush" && tool !== "eraser";
        $("auto-tools").hidden = tool !== "auto";
        $("point-tools").hidden = auto === "full";
        $("point-labels").hidden = !smart;
        $("fill-holes-row").hidden = !smart;
        $("point-estimate").hidden = tool !== "pick" || !editor.pointEstimate;
        $("crop-tools").hidden = tool !== "crop";
        $("surface-restore").hidden = !surface || surface.version < 2;
        $("mask-conflict").hidden = !conflict;
        pressed("point-include", label === 1);
        pressed("point-exclude", label === 0);
        const countLabel = `Точек: ${points.length} из ${smart ? 8 : 1}`;
        if ($("point-count").textContent !== countLabel) text("point-count", countLabel);
        text("tool-help", {
            brush: "Пальцем или мышью добавляйте выделение. Два пальца меняют масштаб.",
            eraser: "Уберите из выделения мебель, розетки и другие детали.",
            pan: "Перемещайте увеличенное фото пальцем или мышью.",
            pick: "Коснитесь нужного участка. Полученный цвет приблизительный и зависит от освещения.",
            crop: editor.corners.length === 2 ? "Проверьте рамку и сохраните обрезанную версию." :
                editor.corners.length ? "Коснитесь противоположного угла." : "Коснитесь первого угла области, которую хотите оставить.",
            auto: smart ? "Поставьте точки на поверхности (+), а при необходимости и на фоне (−)." : auto === "edges" ? "Коснитесь фотографии внутри нужной поверхности." : "Выделится вся фотография. Нажмите «Применить выделение».",
        }[tool]);
        allow("editor-mask", active);
        allow("editor-color", active && ready);
        allow("editor-variants", active);
        allow("brush-size", active);
        allow("auto-mode", active);
        allow("point-include", active);
        allow("point-exclude", active);
        allow("fill-holes", active);
        allow("point-undo", active && points.length > 0);
        allow("selection-run", active && (auto === "full" || points.some(point => point.label === 1)));
        allow("mask-undo", active && board.canUndo);
        allow("mask-save", active && dirty && !conflict);
        allow("mask-save-copy", active && conflict && dirty);
        allow("mask-reopen", active && conflict);
        allow("surface-new", active);
        allow("surface-restore", active && !conflict && surface?.version > 1);
        allow("crop-save", active && !!cropRectangle()?.slice(2).every(value => value >= 2));
        allow("crop-reset", active && editor.corners.length > 0);
        allow("paint-finish", active);
        allow("lighting-mode", active && (!$("lighting-views").disabled || !$("lighting-iid").disabled || !$("lighting-simulation").disabled));
        for (const id of referenceFields) allow(id, active && $(id).options.length > 1);
        const canRender = active && ready && !!hex && (editor.lighting !== "views" || editor.references.some(Boolean))
            && (editor.lighting !== "simulation" || !!(editor.glare || editor.lightPoint));
        allow("preview-render", canRender);
        allow("preview-finishes", canRender);
        allow("preview-save", canRender && !!preview && preview.hex === hex && preview.finish === $("paint-finish").value && !preview.saved);
        allow("color-add-favorite", active && !!hex);
        allow("catalog-run", active && ($("catalog-source").value === "photo" ? ready : !!hex));
        allow("compare-variants", active && !!first && !!second && first !== second);
        text("compare-hint", first && second && first === second ? "Выберите два разных варианта." : "Выберите два варианта этой версии фото.");
        allow("compare-first", editor.variants.items.length > 1);
        allow("compare-second", editor.variants.items.length > 1);
        allow("view-original", active);
        allow("comparison-range", active);
        zoomChanged(board.zoom);
        if (step === "mask" && dirty !== nativeConfirmation) syncTelegram();
    }

    function zoomChanged(zoom) {
        text("zoom-fit", `${Math.round(zoom * 100)} %`);
        allow("zoom-out", !board.interacting && zoom > 1);
        allow("zoom-fit", !board.interacting && zoom > 1);
        allow("zoom-in", !board.interacting && zoom < 6);
    }

    function clearPreview() {
        if (editor.finishPreviews) {
            for (const preview of editor.finishPreviews.values()) preview.image.close?.();
            editor.finishPreviews = null;
        } else editor.preview?.image.close?.();
        editor.preview = null;
        if (editor.step === "color") editor.showOriginal = false;
    }

    function clearMaskResults() {
        clearPreview();
        editor.estimate = null;
        renderEstimate();
        clearCatalog();
    }

    function maskEdited() {
        clearMaskResults();
        updateEditorControls();
    }

    function switchStep(step) {
        if (busy || board.interacting || (step === "color" && !maskReady())) return;
        editor.step = step;
        editor.showOriginal = false;
        syncEditorView();
        if (step === "variants" && !editor.variants.number) action("Загружаем варианты…", () => loadVariants());
    }

    function renderSurfaces() {
        const list = editor.surfaces;
        $("surfaces-list").replaceChildren(...list.items.map((item, i) => {
            const isCurrent = editor.surface?.id === item.id;
            const [line, open] = listItem(`Поверхность ${i + 1}`, `Маска · версия ${item.version}`, async () => {
                if (board.interacting || (isCurrent && !editor.conflict)) return;
                if (!await mayDiscard()) return;
                action("Открываем выделение…", () => isCurrent ? reopenSurface() : loadSurface(item));
            }, null, isCurrent);
            open.dataset.surfaceId = item.id;
            return line;
        }));
        pageControls("surfaces", list, "Загрузить поверхности", "Показать ещё поверхности");
    }

    async function loadSurfaces() {
        await nextPage(editor.surfaces, `${editorPath()}/surfaces`);
        renderSurfaces();
    }

    function resetSurface(item, image = null) {
        board.replaceMask(image, true);
        editor.surface = item;
        editor.savedEdit = board.editId;
        editor.conflict = null;
        editor.draft = null;
        editor.points = [];
        editor.corners = [];
        editor.tool = "brush";
        editor.label = 1;
        clearMaskResults();
        renderSurfaces();
        syncEditorView();
        syncTelegram();
    }

    async function loadSurface(item) {
        const blob = await api(`${maskPath(item.id)}?version=${encodeURIComponent(item.version)}`, {responseType: "blob"});
        const image = await decodeRaster(blob, editor.photo, "выделение");
        try { resetSurface(item, image); } finally { image.close?.(); }
    }

    async function reopenSurface() {
        const id = editor.conflict || editor.surface?.id;
        const current = await api(surfacePath(id));
        await loadSurface(current);
        insertFirst(editor.surfaces, current);
        renderSurfaces();
    }

    function showPointEstimate() {
        const hex = hexOf(editor.pointEstimate?.hex);
        const result = $("point-estimate-result");
        result.replaceChildren();
        if (hex) result.append(colorDot(hex), document.createTextNode(` Примерный цвет: ${hex}. Это не измерение краски.`));
        $("point-estimate-use").hidden = !hex;
    }

    function pointOnPhoto(x, y) {
        if (!editor) return;
        if (editor.tool === "crop") {
            if (editor.corners.length === 2) editor.corners = [];
            editor.corners.push({x, y, label: 1});
            syncEditorView();
        } else if (editor.tool === "pick") {
            action("Оцениваем цвет по фото…", async () => {
                editor.pointEstimate = null;
                editor.sample = {x, y, label: 1};
                showPointEstimate();
                syncEditorView();
                editor.pointEstimate = await api(`${editorPath()}/estimate`, {method: "POST", json: {point: [x, y]}, deadline: 65000});
                showPointEstimate();
            });
        } else {
            addPoint(x, y);
        }
    }

    function addPoint(x, y) {
        if (!editor || editor.tool !== "auto" || editor.auto === "full") return;
        if (editor.auto === "edges") {
            editor.points = [{x, y, label: 1}];
        } else {
            const i = editor.points.findIndex(point => point.x === x && point.y === y);
            if (i !== -1) editor.points[i] = {x, y, label: editor.label};
            else if (editor.points.length < 8) editor.points.push({x, y, label: editor.label});
            else { notify("Можно поставить до восьми точек. Уберите одну, чтобы добавить новую.", "error"); return; }
        }
        board.setTool("auto", editor.points);
        updateEditorControls();
    }

    function selectMask() {
        const {auto: mode, points} = editor;
        action(mode === "smart" ? "Ищем поверхность. Первый запуск модели может занять минуту или больше…" : "Выделяем поверхность…", async () => {
            if (mode === "full") {
                board.replaceMask(null);
            } else {
                const {signal} = selectionController = new AbortController();
                $("cancel-selection").hidden = false;
                try {
                    const blob = await api(`${editorPath()}/selection`, {
                        method: "POST", json: {mode, points, fill_small_holes: mode === "smart" && $("fill-holes").checked},
                        responseType: "blob", deadline: mode === "smart" ? 150000 : 60000, cancel: signal,
                    });
                    const image = await decodeRaster(blob, editor.photo, "выделение");
                    try {
                        if (!signal.aborted) board.replaceMask(image);
                    } finally { image.close?.(); }
                } catch (error) {
                    if (!signal.aborted) throw error;
                } finally {
                    selectionController = null;
                    $("cancel-selection").hidden = true;
                }
                if (signal.aborted) return "Ожидание отменено. Выделение не изменилось.";
            }
            editor.tool = "brush";
            syncEditorView();
            return "Проверьте выделение. Его можно поправить кистью или ластиком.";
        });
    }

    function saveMask(asNew = false) {
        action("Сохраняем выделение…", async () => {
            const blob = await board.png();
            if (!blob) throw new UserError(errors.get("empty_mask"));
            const existing = !asNew && editor.surface;
            if (!existing && editor.draft?.edit !== board.editId) editor.draft = {id: newUUID(), edit: board.editId};
            const path = existing ? `${maskPath(existing.id)}?expected_version=${encodeURIComponent(existing.version)}` : `${editorPath()}/mask?draft_id=${editor.draft.id}`;
            let item;
            try {
                item = await api(path, {method: existing ? "PUT" : "POST", body: blob, contentType: "image/png", deadline: 65000});
            } catch (error) {
                if (error.status === 409 && (!error.code || error.code === "mask_changed" || error.code === "conflict")) {
                    editor.conflict = existing?.id || editor.draft.id;
                    editor.draft = null;
                    updateEditorControls();
                    throw new UserError(errors.get("mask_changed"));
                }
                throw error;
            }
            clearPreview();
            editor.surface = item;
            editor.savedEdit = board.editId;
            editor.conflict = null;
            editor.draft = null;
            editor.points = [];
            if (!editor.surfaces.items.some(row => row.id === item.id)) insertFirst(editor.surfaces, item);
            else editor.surfaces.items = editor.surfaces.items.map(row => row.id === item.id ? item : row);
            renderSurfaces();
            editor.step = "color";
            editor.showOriginal = false;
            syncEditorView();
            syncTelegram();
            $("color-title").setAttribute("tabindex", "-1");
            $("color-title").focus();
            return "Маска сохранена. Выберите оттенок.";
        });
    }

    for (const step of steps) click(`editor-${step}`, () => switchStep(step));
    for (const tool of tools) {
        const control = $(`tool-${tool}`);
        const activate = () => {
            if (!editor || busy || board.interacting || editor.tool === tool) return;
            editor.tool = tool;
            editor.corners = [];
            if (tool === "pick") showPointEstimate();
            syncEditorView();
            if (tool === "pick") showStage();
        };
        control.addEventListener("click", activate);
        // Some mobile clients suppress the synthesized click immediately after a canvas gesture.
        let touch;
        control.addEventListener("pointerdown", event => {
            if (event.pointerType === "touch" && event.isPrimary && !control.disabled) {
                touch = [event.pointerId, event.clientX, event.clientY];
            }
        });
        control.addEventListener("pointercancel", () => { touch = null; });
        control.addEventListener("pointerup", event => {
            if (touch?.[0] !== event.pointerId) return;
            const [, x, y] = touch;
            touch = null;
            if (!control.disabled && Math.hypot(event.clientX - x, event.clientY - y) < 12
                    && control.contains(document.elementFromPoint(event.clientX, event.clientY))) activate();
        });
    }
    click("zoom-in", () => board.setZoom(board.zoom * 1.4));
    click("zoom-out", () => board.setZoom(board.zoom / 1.4));
    click("zoom-fit", () => board.setZoom(1));
    $("brush-size").addEventListener("input", event => { board.brushSize = +event.target.value; });
    $("auto-mode").addEventListener("change", event => {
        editor.auto = event.target.value;
        editor.points = [];
        editor.label = 1;
        syncEditorView();
    });
    click("point-include", () => { editor.label = 1; updateEditorControls(); });
    click("point-exclude", () => { editor.label = 0; updateEditorControls(); });
    click("point-undo", () => { editor.points.pop(); syncEditorView(); });
    click("selection-run", selectMask);
    click("cancel-selection", () => selectionController?.abort());
    click("mask-undo", () => board.undo());
    click("mask-save", () => saveMask());
    click("mask-save-copy", () => saveMask(true));
    click("mask-reopen", async () => {
        if (await mayDiscard()) action("Проверяем версию выделения…", reopenSurface);
    });
    click("surfaces-more", () => action("Загружаем поверхности…", loadSurfaces));
    click("surface-new", async () => {
        if (await mayDiscard()) resetSurface(null);
    });
    click("surface-restore", async () => {
        if (!await mayDiscard()) return;
        action("Восстанавливаем предыдущую маску…", async () => {
            const {id, version} = editor.surface;
            const restored = await api(`${surfacePath(id)}/restore`, {
                method: "POST", json: {expected_version: version, version: version - 1}, deadline: 65000,
            });
            insertFirst(editor.surfaces, restored);
            await loadSurface(restored);
            return "Предыдущая маска сохранена как новая версия.";
        });
    });
    $("mask-file").addEventListener("change", async event => {
        const file = event.target.files[0];
        event.target.value = "";
        if (!file || !await mayDiscard()) return;
        action("Открываем маску…", async () => {
            if (file.size > 8 * oneMiB) throw new UserError("Маска больше 8 МиБ.");
            const header = new Uint8Array(await file.slice(0, 26).arrayBuffer());
            if (header.length !== 26 || ![137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82].every((byte, i) => header[i] === byte)
                || header[24] !== 8 || ![0, 6].includes(header[25])) {
                throw new UserError("Выберите PNG-маску с 8-битными градациями серого или прозрачностью.");
            }
            const dimensions = new DataView(header.buffer);
            if (dimensions.getUint32(16) !== editor.photo.width || dimensions.getUint32(20) !== editor.photo.height) {
                throw new UserError("Размер маски должен совпадать с размером фотографии.");
            }
            const image = await decodeRaster(file, editor.photo, "выделение");
            try { board.replaceMask(image, false, header[25] === 6 ? "alpha" : "gray"); }
            finally { image.close?.(); }
            editor.tool = "brush";
            syncEditorView();
            showStage();
            return "Маска загружена для правки. Сохраните её, чтобы применить.";
        });
    });

    function swatch(name, rawHex) {
        const hex = hexOf(rawHex);
        if (!hex) return null;
        const node = button("", "swatch", () => setTarget(hex));
        node.dataset.hex = hex;
        node.setAttribute("aria-label", name === hex ? hex : `${name}, ${hex}`);
        node.append(colorDot(hex), make("span", "", name));
        return node;
    }

    function renderPalette() {
        $("palette").replaceChildren(...(workspace.palette || []).map(item => swatch(item.name, item.hex)).filter(Boolean));
        markSwatches();
    }

    function renderFavoriteChips() {
        const visible = editor.favoritesVisible;
        $("color-favorites").hidden = !visible;
        $("color-favorites-empty").hidden = !visible || !favorites.number || favorites.items.length > 0;
        $("color-favorites-more").hidden = !visible || (favorites.number > 0 && !favorites.more);
        text("color-favorites-more", favorites.number ? "Показать ещё оттенки" : "Загрузить оттенки");
        $("color-load-favorites").setAttribute("aria-expanded", String(visible));
        text("color-load-favorites", visible ? "Скрыть избранные оттенки" : "Оттенки из избранного");
        $("color-favorites").replaceChildren(...(visible ? favorites.items.map(item => swatch(item.hex, item.hex)).filter(Boolean) : []));
        markSwatches();
    }

    function markSwatches() {
        const hex = hexOf($("target-hex").value);
        for (const node of document.querySelectorAll(".swatch")) node.setAttribute("aria-pressed", String(node.dataset.hex === hex));
    }

    function setTarget(raw) {
        const old = hexOf($("target-hex").value);
        $("target-hex").value = raw;
        onTarget(old);
    }

    function onTarget(previous) {
        const input = $("target-hex");
        const hex = hexOf(input.value);
        input.setAttribute("aria-invalid", String(!!input.value && !hex));
        if (hex) $("color-picker").value = hex.toLowerCase();
        if (editor.preview && editor.preview.hex !== hex) clearPreview();
        if (hex !== previous && $("catalog-source").value === "target") clearCatalog();
        markSwatches();
        syncEditorView();
    }

    function showStage() { $("photo-stage").scrollIntoView({block: "nearest"}); }

    function surfaceVersion() {
        return {surface_id: editor.surface.id, version: editor.surface.version};
    }

    function renderReferences() {
        const {lighting, references, photo: main} = editor;
        $("light-setup").hidden = lighting !== "simulation";
        $("lighting-references").hidden = !["views", "iid"].includes(lighting);
        $("lighting-help").hidden = $("lighting-references").hidden;
        if (lighting === "simulation") {
            const {items, more, number} = project.photos;
            const choices = items.filter(photo => isReference(photo, main));
            const selected = editor.lightPhoto;
            if (selected && !choices.some(photo => photo.id === selected.id)) choices.unshift(selected);
            $("light-photo").replaceChildren(new Option("Выберите общий кадр", ""), ...choices.map(photo => new Option(photoTitle(photo), photo.id)));
            $("light-photo").value = selected?.id || "";
            $("light-more").hidden = number > 0 && !more;
            drawLightPhoto();
            drawGlarePhoto();
            return;
        }
        if (lighting === "standard") return;
        text("lighting-help", lighting === "views" ? "Выберите один или два снимка той же поверхности." : "До двух ракурсов, можно без них.");
        const photos = project.photos;
        const choices = photos.items.filter(photo => isReference(photo, main));
        for (const [i, id] of referenceFields.entries()) {
            const selected = references[i], other = references[1 - i];
            const options = choices.filter(photo => photo.image_id !== other?.image_id);
            if (selected && !options.some(photo => photo.id === selected.id)) options.unshift(selected);
            $(id).replaceChildren(new Option("Не выбран", ""), ...options.map(photo => new Option(`${photoTitle(photo)} · ${photoDetail(photo)}`, photo.id)));
            $(id).value = selected?.id || "";
        }
        $("references-empty").hidden = !photos.number || choices.length > 0 || references.some(Boolean);
        text("references-empty", photos.more ? "На этой странице нет подходящих фото. Загрузите ещё." : "Нет других доступных фото проекта.");
        $("references-more").hidden = photos.number > 0 && !photos.more;
        text("references-more", photos.number ? "Показать ещё фото" : "Загрузить фото проекта");
    }

    function drawGlarePhoto() {
        drawMarkedPhoto($("glare-map"), board.photo, editor.glare);
        $("glare-reset").hidden = !editor.glare;
    }

    function drawLightPhoto() {
        const canvas = $("light-map"), image = editor.lightImage;
        canvas.hidden = !image;
        allow("light-x", !!image);
        allow("light-y", !!image);
        const [x, y] = editor.lightPoint || [500, 500];
        $("light-x").value = x;
        $("light-y").value = y;
        if (image) drawMarkedPhoto(canvas, image, editor.lightPoint);
    }

    function drawMarkedPhoto(canvas, image, point) {
        canvas.width = Math.min(image.width, 640);
        canvas.height = Math.max(1, Math.round(image.height * canvas.width / image.width));
        const ctx = canvas.getContext("2d");
        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
        if (!point) return;
        const [x, y] = point;
        ctx.beginPath();
        ctx.arc(x * canvas.width / 1000, y * canvas.height / 1000, 8, 0, 2 * Math.PI);
        ctx.lineWidth = 5;
        ctx.strokeStyle = "#111";
        ctx.stroke();
        ctx.lineWidth = 2;
        ctx.strokeStyle = "#fff";
        ctx.stroke();
    }

    const glareControls = ["glare-x", "glare-y", "glare-width", "glare-strength"];
    function updateGlare() {
        if (busy || editor.lighting !== "simulation") return;
        editor.glare = glareControls.map(id => +$(id).value);
        clearPreview();
        drawGlarePhoto();
        syncEditorView();
    }
    for (const id of glareControls) $(id).addEventListener("input", updateGlare);
    $("glare-map").addEventListener("click", event => {
        if (busy) return;
        const box = event.currentTarget.getBoundingClientRect();
        $("glare-x").value = Math.round(1000 * (event.clientX - box.left) / box.width);
        $("glare-y").value = Math.round(1000 * (event.clientY - box.top) / box.height);
        updateGlare();
    });
    click("glare-reset", () => {
        editor.glare = null;
        clearPreview();
        drawGlarePhoto();
        syncEditorView();
    });

    async function loadLightPhoto() {
        const photo = editor.lightPhoto;
        if (!photo) return;
        if (!editor.lightImage) editor.lightImage = await decodeRaster(await api(`${photoPath(photo.id)}/raster`, {responseType: "blob"}), photo, "кадр со светом");
        drawLightPhoto();
    }

    function setLightPoint(x, y) {
        if (busy || !editor?.lightImage || editor.lighting !== "simulation") return;
        editor.lightPoint = [x, y].map(value => Math.round(Math.max(0, Math.min(1000, value))));
        clearPreview();
        drawLightPhoto();
        syncEditorView();
    }

    $("light-map").addEventListener("click", event => {
        const box = event.currentTarget.getBoundingClientRect();
        setLightPoint(1000 * (event.clientX - box.left) / box.width, 1000 * (event.clientY - box.top) / box.height);
    });
    for (const id of ["light-x", "light-y"]) $(id).addEventListener("input", () => setLightPoint(+$("light-x").value, +$("light-y").value));
    $("light-photo").addEventListener("change", event => action("Открываем кадр со светом…", async () => {
        editor.lightImage?.close?.();
        editor.lightImage = editor.lightPoint = null;
        editor.lightPhoto = project.photos.items.find(photo => photo.id === event.target.value) || null;
        clearPreview();
        renderReferences();
        syncEditorView();
        await loadLightPhoto();
    }));
    click("light-more", () => action("Загружаем фото проекта…", async () => {
        await loadPhotos();
        renderReferences();
    }));

    $("lighting-mode").addEventListener("change", event => {
        if (editor.lighting === event.target.value) return;
        editor.lighting = event.target.value;
        clearPreview();
        renderReferences();
        syncEditorView();
        if (editor.lighting === "simulation" && editor.lightPhoto && !editor.lightImage) action("Открываем кадр со светом…", loadLightPhoto);
    });
    for (const [i, id] of referenceFields.entries()) $(id).addEventListener("change", event => {
        const candidate = project.photos.items.find(photo => photo.id === event.target.value);
        editor.references[i] = candidate || null;
        clearPreview();
        renderReferences();
        syncEditorView();
    });
    click("references-more", () => action("Загружаем фото проекта…", async () => {
        await loadPhotos();
        renderReferences();
    }));

    function readLightingPreview(headers, request) {
        const id = headers.get("X-Lighting-Preview");
        const mode = headers.get("X-Lighting-Mode");
        const status = headers.get("X-Lighting-Status");
        const count = headers.get("X-Lighting-References");
        if (!uuidPattern.test(id || "") || mode !== request.lighting || !["reflections_detected", "no_reflection_evidence"].includes(status)
                || !/^[0-2]$/.test(count || "") || +count > request.reference_ids.length || (mode === "views" && +count === 0)) {
            throw new UserError("Не удалось подтвердить учёт освещения. Повторите предпросмотр или выберите «Обычный».");
        }
        return {id, mode, status, count: +count};
    }

    function lightingSummary({mode, status, count}, requested) {
        if (mode === "simulation") return "Показан условный блик по вашим настройкам. Это симуляция, а не прогноз реального отражения.";
        const referenceCount = requested ? `${count} из ${requested}` : count;
        const evidence = status === "reflections_detected" ? "Есть признаки бликов. Это не измерение глянца." :
            "Надёжных бликов нет, поэтому матовый и глянцевый предпросмотры одинаковы.";
        const fallback = requested && !count ? " Ракурсы не совместились: использовано только основное фото." : "";
        return `Учтено ракурсов: ${referenceCount}.${fallback} ${evidence}`;
    }

    $("target-hex").addEventListener("input", () => onTarget(null));
    $("target-hex").addEventListener("blur", event => {
        const hex = hexOf(event.target.value);
        if (hex) event.target.value = hex;
    });
    $("color-picker").addEventListener("input", event => setTarget(event.target.value.toUpperCase()));
    $("paint-finish").addEventListener("change", () => {
        const finish = $("paint-finish").value;
        if (editor.finishPreviews) editor.preview = editor.finishPreviews.get(finish);
        else if (editor.preview?.finish !== finish) clearPreview();
        syncEditorView();
    });
    for (const finish of finishNames.keys()) click(`finish-${finish}`, () => {
        $("paint-finish").value = finish;
        editor.preview = editor.finishPreviews.get(finish);
        editor.showOriginal = false;
        syncEditorView();
        showStage();
    });
    async function renderFinish(finish) {
        const hex = requireHex($("target-hex").value);
        const request = {...surfaceVersion(), hex, finish};
        const enhanced = editor.lighting !== "standard";
        if (enhanced) {
            request.lighting = editor.lighting;
            request.reference_ids = editor.references.filter(Boolean).map(photo => photo.id);
            if (editor.lighting === "simulation") {
                request.reference_ids = [];
                if (editor.glare) request.glare = editor.glare;
                else {
                    request.reference_ids = [editor.lightPhoto.id];
                    request.light_point = editor.lightPoint;
                }
            }
        }
        const result = await api(`${editorPath()}/preview`, {method: "POST", json: request, responseType: "blob", withHeaders: enhanced, deadline: 95000});
        const lightingInfo = enhanced ? readLightingPreview(result.headers, request) : null;
        const image = await decodeRaster(enhanced ? result.blob : result, editor.photo, "предпросмотр");
        return {request, hex, finish, image, lighting: lightingInfo?.mode, lightingInfo, saved: false};
    }
    click("preview-render", () => action("Готовим предпросмотр цвета…", async () => {
        clearPreview();
        syncEditorView();
        editor.preview = await renderFinish($("paint-finish").value);
        syncEditorView();
        showStage();
        return "Предпросмотр готов. Вариант ещё не сохранён.";
    }));
    click("preview-finishes", () => action("Готовим три финиша…", async () => {
        clearPreview();
        syncEditorView();
        const previews = new Map();
        try {
            for (const finish of finishNames.keys()) previews.set(finish, await renderFinish(finish));
        } catch (error) {
            for (const preview of previews.values()) preview.image.close?.();
            throw error;
        }
        editor.finishPreviews = previews;
        editor.preview = previews.get($("paint-finish").value);
        syncEditorView();
        showStage();
        return "Три финиша готовы. Переключайте их под предпросмотром.";
    }));
    click("preview-save", () => action("Сохраняем вариант…", async () => {
        const {preview} = editor;
        const request = preview.lightingInfo ? {...preview.request, preview_id: preview.lightingInfo.id} : preview.request;
        let result;
        try {
            result = await api(`${editorPath()}/variants`, {method: "POST", json: request, deadline: 95000});
        } catch (error) {
            if (preview.lightingInfo && (["lighting_preview_expired", "lighting_preview_changed", "lighting_invalid_references", "mask_changed"].includes(error.code) || error.status === 404)) {
                clearPreview();
                syncEditorView();
            }
            throw error;
        }
        preview.saved = true;
        insertFirst(editor.variants, result);
        renderVariants();
        return "Вариант сохранён. Его можно открыть на вкладке «Варианты».";
    }));
    click("view-original", () => {
        editor.showOriginal = !editor.showOriginal;
        syncEditorView();
    });

    function dropComparison() {
        editor.comparison?.first.image.close?.();
        editor.comparison?.second.image.close?.();
        editor.comparison = null;
    }

    function dropVariantView() {
        editor.viewing?.image.close?.();
        editor.viewing = null;
        editor.showOriginal = false;
    }

    function renderVariants() {
        const list = editor.variants;
        $("variants-list").replaceChildren(...list.items.map(item => {
            const label = variantLabel(item);
            const [line, open] = listItem(label, dateLabel(item.created_at), () => action("Открываем вариант…", () => openVariant(item)), item.hex, editor.viewing?.id === item.id);
            open.dataset.variantId = item.id;
            const remove = button("Удалить", "danger", () => removeVariant(item));
            remove.setAttribute("aria-label", `Удалить вариант ${label}`);
            line.append(remove);
            return line;
        }));
        for (const [index, id] of ["compare-first", "compare-second"].entries()) {
            const select = $(id);
            const old = select.value;
            const options = list.items.map(item => {
                const label = [variantLabel(item), dateLabel(item.created_at)].filter(Boolean).join(" · ");
                return new Option(label, item.id);
            });
            select.replaceChildren(new Option("Выберите вариант", ""), ...options);
            const fallback = index ? list.items.find(item => item.id !== $("compare-first").value) : list.items[0];
            select.value = list.items.some(item => item.id === old) ? old : fallback?.id || "";
        }
        pageControls("variants", list, "Загрузить варианты", "Показать ещё варианты");
    }

    async function loadVariants(reset = false) {
        await nextPage(editor.variants, `${editorPath()}/variants`, reset);
        renderVariants();
    }

    async function openVariant(item) {
        const blob = await api(`${variantPath(item.id)}/raster`, {responseType: "blob"});
        const image = await decodeRaster(blob, editor.photo, "сохранённый вариант");
        dropVariantView();
        dropComparison();
        editor.viewing = {...item, hex: hexOf(item.hex), image};
        renderVariants();
        syncEditorView();
        showStage();
    }

    async function removeVariant(item) {
        if (!await decide("Удалить сохранённый вариант? Фото и выделение останутся в проекте.", "Удалить вариант")) return;
        action("Удаляем вариант…", async () => {
            await api(variantPath(item.id), {method: "DELETE", responseType: "none"});
            if (editor.viewing?.id === item.id) dropVariantView();
            if ([editor.comparison?.first.id, editor.comparison?.second.id].includes(item.id)) dropComparison();
            editor.variants.items = editor.variants.items.filter(other => other.id !== item.id);
            renderVariants();
            syncEditorView();
            await loadVariants(true);
            return "Вариант удалён.";
        });
    }

    click("variants-more", () => action("Загружаем варианты…", () => loadVariants()));
    for (const id of ["compare-first", "compare-second"]) $(id).addEventListener("change", () => {
        dropComparison();
        syncEditorView();
    });
    click("compare-variants", () => action("Загружаем два варианта…", async () => {
        const [first, second] = ["compare-first", "compare-second"].map(id => editor.variants.items.find(item => item.id === $(id).value));
        if (!first || !second || first.id === second.id) throw new UserError("Выберите два разных варианта этой версии фото.");
        const [a, b] = await Promise.all([first, second].map(item => api(`${variantPath(item.id)}/raster`, {responseType: "blob"})));
        const firstImage = await decodeRaster(a, editor.photo, "левый вариант");
        let secondImage;
        try { secondImage = await decodeRaster(b, editor.photo, "правый вариант"); } catch (error) {
            firstImage.close?.();
            throw error;
        }
        dropVariantView();
        dropComparison();
        editor.comparison = {first: {...first, image: firstImage}, second: {...second, image: secondImage}, ratio: 0.5};
        syncEditorView();
        showStage();
    }));
    $("comparison-range").addEventListener("input", event => {
        const {first, second} = editor.comparison;
        const ratio = editor.comparison.ratio = Number(event.target.value) / 100;
        board.show({kind: "split", first: first.image, second: second.image, ratio});
    });

    function renderFavorites() {
        $("favorites-list").replaceChildren(...favorites.items.map(item => {
            const hex = hexOf(item.hex);
            if (!hex) return null;
            const [line, use] = listItem(hex, "", () => {
                $(`compare-color-${$("compare-favorite-side").value}`).value = hex.toLowerCase();
                $("compare-colors-result").hidden = true;
                notify(`Цвет ${hex} выбран для сравнения.`);
            }, hex);
            use.dataset.favoriteId = item.id;
            use.setAttribute("aria-label", `${hex} для сравнения`);
            const remove = button("Удалить", "danger", () => action("Удаляем оттенок из избранного…", async () => {
                await api(`favorites/${encodeURIComponent(item.id)}`, {method: "DELETE", responseType: "none"});
                favorites.items = favorites.items.filter(old => old.id !== item.id);
                renderFavorites();
                await loadFavorites(true);
                return "Оттенок удалён из избранного.";
            }));
            remove.setAttribute("aria-label", `Удалить ${hex} из избранного`);
            line.append(remove);
            return line;
        }).filter(Boolean));
        pageControls("favorites", favorites, "Загрузить избранное", "Показать ещё оттенки");
    }

    async function loadFavorites(reset = false) {
        await nextPage(favorites, "favorites", reset);
        renderFavorites();
        if (editor) renderFavoriteChips();
    }

    async function saveFavorite(hex) {
        const item = await api("favorites", {method: "POST", json: {hex}});
        insertFirst(favorites, item);
        renderFavorites();
        if (editor) renderFavoriteChips();
        return `Цвет ${hex} в избранном.`;
    }

    click("open-favorites", () => {
        show("favorites");
        renderFavorites();
        if (!favorites.number) action("Загружаем избранное…", () => loadFavorites());
    });
    click("favorites-more", () => action("Загружаем оттенки…", () => loadFavorites()));
    click("color-favorites-more", () => action("Загружаем оттенки…", () => loadFavorites()));
    click("color-load-favorites", () => {
        editor.favoritesVisible = !editor.favoritesVisible;
        renderFavoriteChips();
        if (editor.favoritesVisible && !favorites.number) action("Загружаем избранное…", () => loadFavorites());
    });
    click("color-add-favorite", () => action("Добавляем оттенок…", () => saveFavorite(requireHex($("target-hex").value))));
    submit("favorite-add-form", () => action("Добавляем оттенок…", () => saveFavorite(requireHex($("favorite-picker").value))));
    for (const id of ["compare-color-first", "compare-color-second"]) {
        $(id).addEventListener("input", () => { $("compare-colors-result").hidden = true; });
    }
    submit("compare-colors-form", () => action("Сравниваем цвета…", async () => {
        const first = requireHex($("compare-color-first").value);
        const second = requireHex($("compare-color-second").value);
        const result = await api("compare-colors", {method: "POST", json: {first, second}});
        $("compare-colors-result").hidden = false;
        $("compare-colors-result").replaceChildren(colorDot(first), colorDot(second),
            document.createTextNode(` ΔE00 ${decimalFormat.format(result.delta_e00)} · ΔE76 ${decimalFormat.format(result.delta_e76)}.`));
    }));

    function renderEstimate() {
        const estimate = editor.estimate;
        const hex = hexOf(estimate?.hex);
        $("estimate-result").hidden = $("estimate-use").hidden = !hex;
        text("estimate-result", hex ? `Оценка: ${hex} · Пикселей в выборке: ${estimate.sample_count}.` : "");
    }

    function clearCatalog() { $("catalog-results").replaceChildren(); }

    function renderCatalog(mode, {items, excluded}) {
        const title = mode === "demo" ? "Демонстрационные цвета: не для покупки." : "Официальные цифровые каталоги";
        const list = make("ul", "catalog-items");
        for (const item of items) {
            const li = make("li");
            const name = mode === "demo" ? demoNames.get(item.name) || item.name : item.name;
            const match = [name, item.code, hexOf(item.hex)].filter(Boolean).join(" · ");
            const provenance = [item.manufacturer, item.collection, item.source, item.version ? `Версия ${item.version}` : ""].filter(Boolean).join(" · ");
            li.append(colorDot(item.hex), make("strong", "", `${match} · ΔE00 ${decimalFormat.format(item.delta_e00)}`));
            if (provenance) li.append(make("small", "", provenance));
            if (hexOf(item.hex)) li.append(button("Выбрать оттенок", "quiet", () => setTarget(item.hex)));
            list.append(li);
        }
        const result = $("catalog-results");
        result.replaceChildren(make("p", "result", title));
        result.append(items.length ? list : make("p", "muted", mode === "official" ? "Нет подходящих цветов в официальных каталогах." : "Нет подходящих демонстрационных цветов."));
        if (excluded > 0) result.append(make("p", "muted", `Не сопоставлено образцов с другими условиями измерения: ${excluded}.`));
    }

    click("estimate-run", () => action("Оцениваем цвет поверхности…", async () => {
        editor.estimate = await api(`${editorPath()}/estimate`, {method: "POST", json: surfaceVersion(), deadline: 65000});
        renderEstimate();
    }));
    click("estimate-use", () => setTarget(hexOf(editor.estimate.hex)));
    click("point-estimate-use", () => {
        if (!editor.pointEstimate) return;
        setTarget(editor.pointEstimate.hex);
        if (maskReady()) switchStep("color");
        else notify("Оттенок выбран. Сохраните маску, чтобы примерить его на фото.");
    });
    for (const id of ["catalog-mode", "catalog-source"]) $(id).addEventListener("change", () => {
        clearCatalog();
        updateEditorControls();
    });
    click("catalog-run", () => action("Сравниваем с каталогом…", async () => {
        const mode = $("catalog-mode").value;
        const payload = $("catalog-source").value === "photo"
            ? {mode, photo: {revision_id: editor.photo.id, ...surfaceVersion()}}
            : {mode, hex: requireHex($("target-hex").value)};
        renderCatalog(mode, await api("catalog", {method: "POST", json: payload, deadline: 65000}));
    }));

    function setWhiteBalance(balance) {
        $("wb-red").value = balance?.red ?? 100;
        $("wb-blue").value = balance?.blue ?? 100;
    }

    submit("white-balance-form", () => action("Сохраняем баланс белого…", async () => {
        const red = Number($("wb-red").value);
        const blue = Number($("wb-blue").value);
        if (![red, blue].every(n => Number.isInteger(n) && n >= 50 && n <= 200)) throw new UserError("Укажите целые значения от 50 до 200 %.");
        editor.photo.white_balance = await api(`${editorPath()}/white-balance`, {method: "PUT", json: {red, blue}});
        setWhiteBalance(editor.photo.white_balance);
        editor.estimate = null;
        editor.pointEstimate = null;
        renderEstimate();
        showPointEstimate();
        clearCatalog();
        return "Баланс белого сохранён. Можно заново оценить цвет.";
    }));
    async function revisePhoto(payload) {
        const revision = await api(`${editorPath()}/revise`, {method: "POST", json: payload, deadline: 65000});
        insertFirst(project.photos, revision);
        try { await openEditor(revision.id, revision); } catch (error) {
            notify(`Версия создана. Откройте её в проекте. ${explanation(error)}`, "error");
        }
    }

    submit("photo-revise-form", async () => {
        if (!await mayDiscard()) return;
        action("Создаём версию фотографии…", () => revisePhoto({rotation: Number($("photo-rotation").value)}));
    });
    click("photo-crop", () => {
        editor.step = "mask";
        editor.tool = "crop";
        editor.corners = [];
        $("photo-settings").open = false;
        syncEditorView();
        showStage();
    });
    click("crop-reset", () => { editor.corners = []; syncEditorView(); });
    click("crop-cancel", () => { editor.corners = []; editor.tool = "brush"; syncEditorView(); });
    click("crop-save", async () => {
        const crop = cropRectangle();
        if (!crop || !await mayDiscard()) return;
        action("Создаём обрезанную версию…", () => revisePhoto({rotation: 0, crop}));
    });
    click("photo-download", () => action("Загружаем исходный файл…", async () => {
        const file = await api(`${editorPath()}/original`, {responseType: "blob", deadline: 65000});
        const extension = {"image/jpeg": "jpg", "image/png": "png", "image/heif": "heif", "image/heic": "heic"}[file.type] || "bin";
        const link = document.createElement("a");
        const url = URL.createObjectURL(file);
        try {
            link.href = url;
            link.download = `ColorReality-original.${extension}`;
            document.body.append(link);
            link.click();
        } finally {
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 30000);
        }
    }));
    click("photo-delete", async () => {
        if (!await decide("Удалить фото, все его версии, выделения и варианты? Это действие нельзя отменить.", "Удалить фото и все версии")) return;
        action("Удаляем фото и все версии…", async () => {
            await api(editorPath(), {method: "DELETE", responseType: "none"});
            const {id, image_id} = editor.photo;
            if (project.upload?.entries.some(({photo}) => photo && (photo.id === id || (image_id && photo.image_id === image_id)))) clearUpload();
            disposeEditor();
            project.photos = newPage();
            renderPhotos();
            show("project");
            try { await loadPhotos(); } catch (error) {
                notify(`Фото удалено. ${explanation(error)}`, "error");
                return;
            }
            return "Фото и все его версии удалены.";
        });
    });

    function updateTheme() { document.documentElement.dataset.theme = telegram?.colorScheme === "dark" ? "dark" : "light"; }
    try { telegram?.BackButton?.onClick?.(back); } catch { /* The in-app button stays available */ }
    telegramCall("onEvent", "themeChanged", updateTheme);
    telegramCall("onEvent", "viewportChanged", () => board.layout());
    updateTheme();
    syncTelegram();
    telegramCall("ready");
    telegramCall("expand");
    start();
})();
