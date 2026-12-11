"use strict";

const $ = id => document.getElementById(id);
const canvas = $("picture");
const shown = canvas.getContext("2d");
const mask = document.createElement("canvas");
const ink = mask.getContext("2d", {willReadFrequently: true});
const overlay = document.createElement("canvas");
const tint = overlay.getContext("2d");
const status = $("status");
const token = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
const url = kind => `./brush/data/${kind}`;
const authorization = {Authorization: `Bearer ${token}`};
const undo = [];
const maxUndo = 4;
let photo, stroke, frame, erase = false, ready = false, saving = false;

function render() {
    frame = null;
    shown.drawImage(photo, 0, 0);
    tint.clearRect(0, 0, mask.width, mask.height);
    tint.drawImage(mask, 0, 0);
    tint.globalCompositeOperation = "source-in";
    tint.fillStyle = "#28e6b6";
    tint.fillRect(0, 0, mask.width, mask.height);
    tint.globalCompositeOperation = "source-over";
    shown.globalAlpha = 0.38;
    shown.drawImage(overlay, 0, 0);
    shown.globalAlpha = 1;
}

function scheduleRender() {
    if (frame == null) frame = requestAnimationFrame(render);
}

function tools() {
    const active = ready && !saving;
    for (const id of ["add", "erase", "pan", "size", "zoom"]) $(id).disabled = !active || !!stroke;
    $("undo").disabled = !active || !!stroke || undo.length === 0;
    $("save").disabled = !active || !!stroke || undo.length === 0;
}

function paintMode(value) {
    erase = value;
    $("add").setAttribute("aria-pressed", String(!erase));
    $("erase").setAttribute("aria-pressed", String(erase));
    $("pan").setAttribute("aria-pressed", "false");
    $("viewport").dataset.draw = "true";
    status.textContent = erase ? "Ластик убирает выделение." : "Кисть добавляет выделение.";
}

function point(event) {
    const box = canvas.getBoundingClientRect();
    return [(event.clientX - box.left) * mask.width / box.width, (event.clientY - box.top) * mask.height / box.height];
}

function dab(from, to) {
    ink.globalCompositeOperation = erase ? "destination-out" : "source-over";
    ink.strokeStyle = ink.fillStyle = "#fff";
    ink.lineCap = "round";
    ink.lineWidth = stroke.width;
    ink.beginPath();
    if (from[0] === to[0] && from[1] === to[1]) {
        ink.arc(to[0], to[1], stroke.width / 2, 0, Math.PI * 2);
        ink.fill();
    } else {
        ink.moveTo(...from);
        ink.lineTo(...to);
        ink.stroke();
    }
    ink.globalCompositeOperation = "source-over";
    scheduleRender();
}

canvas.addEventListener("pointerdown", event => {
    if (!ready || saving || stroke || event.button !== 0 || $("viewport").dataset.draw === "false") return;
    const previous = ink.getImageData(0, 0, mask.width, mask.height);
    if (undo.length === maxUndo) undo.shift();
    undo.push(previous);
    stroke = {id: event.pointerId, last: point(event), width: Math.max(2, Number($("size").value) * mask.width / canvas.clientWidth)};
    canvas.setPointerCapture(event.pointerId);
    dab(stroke.last, stroke.last);
    tools();
});
canvas.addEventListener("pointermove", event => {
    if (stroke?.id !== event.pointerId) return;
    const samples = event.getCoalescedEvents?.();
    for (const sample of samples?.length ? samples : [event]) {
        const next = point(sample);
        dab(stroke.last, next);
        stroke.last = next;
    }
});
for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(event, e => {
        if (stroke?.id === e.pointerId) { stroke = null; tools(); }
    });
}
$("add").onclick = () => paintMode(false);
$("erase").onclick = () => paintMode(true);
$("pan").onclick = () => {
    $("viewport").dataset.draw = "false";
    for (const id of ["add", "erase", "pan"]) $(id).setAttribute("aria-pressed", String(id === "pan"));
    status.textContent = "Прокрутите фото до нужного места, затем выберите кисть или ластик.";
};
$("zoom").onchange = e => {
    $("viewport").dataset.zoom = e.target.value;
    if (e.target.value !== "1") $("pan").click();
};
$("undo").onclick = () => {
    if (undo.length) ink.putImageData(undo.pop(), 0, 0);
    scheduleRender();
    tools();
};

function failure(response) {
    if (response.status === 401) return "Ссылка устарела. Откройте редактор заново из бота.";
    if (response.status === 409) return "Маска уже изменилась или хранилище заполнено. Проверьте поверхность в боте.";
    if (response.status === 422) return "Маска пуста или повреждена. Выделите хотя бы часть фото.";
    return "Редактор временно недоступен. Данные проекта не изменены.";
}

async function load() {
    if (!token) { status.textContent = "Откройте свежую ссылку из бота."; return; }
    try {
        const [imageResponse, maskResponse] = await Promise.all(["photo", "mask"].map(kind => fetch(url(kind), {headers: authorization})));
        if (!imageResponse.ok || !maskResponse.ok) { status.textContent = failure(!imageResponse.ok ? imageResponse : maskResponse); return; }
        photo = await createImageBitmap(await imageResponse.blob());
        for (const layer of [canvas, mask, overlay]) { layer.width = photo.width; layer.height = photo.height; }
        if (maskResponse.status !== 204) {
            const existing = await createImageBitmap(await maskResponse.blob());
            ink.drawImage(existing, 0, 0);
            existing.close();
            const pixels = ink.getImageData(0, 0, mask.width, mask.height);
            for (let i = 0; i < pixels.data.length; i += 4) {
                pixels.data[i + 3] = pixels.data[i];
                pixels.data[i] = pixels.data[i + 1] = pixels.data[i + 2] = 255;
            }
            ink.putImageData(pixels, 0, 0);
        }
        ready = true;
        canvas.hidden = false;
        status.textContent = "Маска готова к правке.";
        tools();
        scheduleRender();
    } catch { status.textContent = "Не удалось открыть фото. Проверьте соединение и ссылку из бота."; }
}

$("save").onclick = async () => {
    saving = true;
    tools();
    status.textContent = "Сохраняем маску…";
    try {
        const blob = await new Promise(resolve => mask.toBlob(resolve, "image/png"));
        if (!blob) throw new Error("No PNG");
        const response = await fetch(url("mask"), {method: "POST", headers: {...authorization, "Content-Type": "image/png"}, body: blob});
        if (response.status === 204) {
            ready = false;
            undo.length = 0;
            status.textContent = "Маска сохранена. Вернитесь в Telegram и откройте «Поверхности».";
        } else {
            status.textContent = failure(response);
        }
    } catch { status.textContent = "Не удалось подтвердить сохранение. Проверьте маску в боте перед повтором."; }
    finally { saving = false; tools(); }
};

load();
