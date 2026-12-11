(() => {
    "use strict";

    const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
    const TINT = [43, 225, 177];
    const pointTools = new Set(["auto", "pick", "crop"]);

    class MaskCanvas {
        static async decode(blob) {
            if (window.createImageBitmap) {
                try { return await createImageBitmap(blob); } catch { /* WebView image fallback */ }
            }
            const url = URL.createObjectURL(blob);
            try {
                return await new Promise((resolve, reject) => {
                    const image = new Image();
                    image.onload = () => resolve(image);
                    image.onerror = () => reject(new Error("Не удалось прочитать изображение."));
                    image.src = url;
                });
            } finally {
                URL.revokeObjectURL(url);
            }
        }

        constructor(viewport, canvas, events) {
            this.viewport = viewport;
            this.canvas = canvas;
            this.events = events;
            this.display = canvas.getContext("2d", {alpha: false});
            this.mask = document.createElement("canvas");
            this.ink = this.mask.getContext("2d", {willReadFrequently: true});
            this.pointers = new Map();
            this.undoStack = [];
            this.points = [];
            this.zoom = 1;
            this.move = [0, 0];
            this.tool = "brush";
            this.brushSize = 30;
            this.editId = this.serial = 0;

            viewport.addEventListener("pointerdown", event => this.down(event));
            viewport.addEventListener("pointermove", event => this.drag(event));
            for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
                viewport.addEventListener(name, event => this.up(event, name !== "pointerup"));
            }
            viewport.addEventListener("wheel", event => {
                if (!event.ctrlKey || !this.photo || this.locked) return;
                event.preventDefault();
                this.setZoom(this.zoom * (event.deltaY < 0 ? 1.2 : 1 / 1.2), [event.clientX, event.clientY]);
            }, {passive: false});
            canvas.addEventListener("keydown", event => this.key(event));
            canvas.addEventListener("blur", () => {
                this.cursor = null;
                this.repaint();
            });
            if (window.ResizeObserver) new ResizeObserver(() => this.layout()).observe(viewport);
            window.addEventListener("resize", () => this.layout());
        }

        get interacting() { return this.pointers.size !== 0; }
        get canUndo() { return this.undoStack.length > 0; }

        open(photo) {
            if (!this.display || !this.ink) throw new Error("В этом браузере недоступен редактор фото.");
            this.close();
            this.photo = photo;
            this.canvas.width = this.mask.width = photo.width;
            this.canvas.height = this.mask.height = photo.height;
            this.zoom = 1;
            this.move = [0, 0];
            this.editId = this.serial = 0;
            this.show({kind: "mask"});
            this.layout();
        }

        close() {
            this.resetGesture();
            this.photo?.close?.();
            this.photo = this.cursor = this.scene = null;
            this.undoStack.length = 0;
            this.points = [];
            this.canvas.width = this.canvas.height = this.mask.width = this.mask.height = 1;
        }

        setTool(tool, points = []) {
            if (this.tool !== tool) this.cursor = null;
            this.tool = this.viewport.dataset.tool = tool;
            this.points = points;
            this.repaint();
        }

        setLocked(locked) {
            if (locked && this.interacting) this.resetGesture();
            this.locked = locked;
            this.viewport.dataset.locked = String(locked);
            this.canvas.setAttribute("aria-disabled", String(locked));
        }

        show(scene) {
            this.scene = scene;
            this.repaint();
        }

        layout() {
            if (!this.photo) return;
            const vw = this.viewport.clientWidth;
            const vh = this.viewport.clientHeight;
            if (!vw || !vh) return;
            this.scale = Math.min(vw / this.mask.width, vh / this.mask.height) * this.zoom;
            const w = this.mask.width * this.scale;
            const h = this.mask.height * this.scale;
            const dx = Math.max(0, (w - vw) / 2);
            const dy = Math.max(0, (h - vh) / 2);
            this.move = [clamp(this.move[0], -dx, dx), clamp(this.move[1], -dy, dy)];
            const x = (vw - w) / 2 + this.move[0];
            const y = (vh - h) / 2 + this.move[1];
            this.canvas.style.width = `${w}px`;
            this.canvas.style.height = `${h}px`;
            this.canvas.style.transform = `translate3d(${x}px, ${y}px, 0)`;
            this.events.zoom(this.zoom);
            this.repaint();
        }

        nativePoint(client, bounds = this.canvas.getBoundingClientRect()) {
            return [(client[0] - bounds.left) * this.mask.width / bounds.width,
                (client[1] - bounds.top) * this.mask.height / bounds.height];
        }

        setZoom(zoom, center, anchor) {
            if (!this.photo) return;
            const box = this.viewport.getBoundingClientRect();
            const at = center || [box.left + box.width / 2, box.top + box.height / 2];
            const [ix, iy] = anchor || this.nativePoint(at);
            this.zoom = clamp(zoom, 1, 6);
            if (this.zoom === 1) {
                this.move = [0, 0];
            } else {
                const scale = Math.min(box.width / this.mask.width, box.height / this.mask.height) * this.zoom;
                this.move = [at[0] - box.left - box.width / 2 - (ix - this.mask.width / 2) * scale,
                    at[1] - box.top - box.height / 2 - (iy - this.mask.height / 2) * scale];
            }
            this.layout();
        }

        repaint() {
            if (this.frame == null) this.frame = requestAnimationFrame(() => {
                this.frame = null;
                this.paintFrame();
            });
        }

        paintFrame() {
            if (!this.photo || !this.scene) return;
            const ctx = this.display;
            const {kind, image, first, second, ratio} = this.scene;
            const {width, height} = this.mask;
            const px = Math.max(0.5, 1 / (this.scale || 1));
            ctx.drawImage(kind === "view" ? image : kind === "split" ? second : this.photo, 0, 0);
            if (kind === "split") {
                const edge = Math.round(width * ratio);
                if (edge > 0) ctx.drawImage(first, 0, 0, edge, height, 0, 0, edge, height);
                if (edge > 0 && edge < width) {
                    ctx.fillStyle = "#172922";
                    ctx.fillRect(edge - px * 2, 0, px * 4, height);
                    ctx.fillStyle = "#fff";
                    ctx.fillRect(edge - px, 0, px * 2, height);
                }
            }
            if (kind === "crop" && this.scene.rectangle) {
                const [x, y, w, h] = this.scene.rectangle;
                ctx.fillStyle = "#0009";
                ctx.fillRect(0, 0, width, y);
                ctx.fillRect(0, y + h, width, height - y - h);
                ctx.fillRect(0, y, x, h);
                ctx.fillRect(x + w, y, width - x - w, h);
                ctx.strokeStyle = "#fff";
                ctx.lineWidth = 1.5 * px;
                ctx.strokeRect(x, y, w, h);
            }
            if (kind !== "mask" && !pointTools.has(this.tool)) return;
            if (kind === "mask") {
                ctx.globalAlpha = 0.43;
                ctx.drawImage(this.mask, 0, 0);
                ctx.globalAlpha = 1;
            }
            if (pointTools.has(this.tool)) {
                this.points.forEach(({x, y, label}) => {
                    x += 0.5;
                    y += 0.5;
                    ctx.beginPath();
                    ctx.arc(x, y, 8 * px, 0, Math.PI * 2);
                    ctx.fillStyle = label ? "#05704e" : "#ab2c3d";
                    ctx.fill();
                    ctx.strokeStyle = "#fff";
                    ctx.lineWidth = 1.75 * px;
                    ctx.stroke();
                    ctx.beginPath();
                    ctx.moveTo(x - 3.5 * px, y);
                    ctx.lineTo(x + 3.5 * px, y);
                    if (label) {
                        ctx.moveTo(x, y - 3.5 * px);
                        ctx.lineTo(x, y + 3.5 * px);
                    }
                    ctx.stroke();
                });
            }
            if (this.cursor) {
                const [x, y] = this.cursor;
                ctx.beginPath();
                ctx.arc(x + 0.5, y + 0.5, 10 * px, 0, Math.PI * 2);
                ctx.lineWidth = 4 * px;
                ctx.strokeStyle = "#192a21";
                ctx.stroke();
                ctx.lineWidth = 1.7 * px;
                ctx.strokeStyle = "#fff";
                ctx.stroke();
            }
        }

        capture() {
            const rgba = this.ink.getImageData(0, 0, this.mask.width, this.mask.height).data;
            const alpha = new Uint8ClampedArray(rgba.length / 4);
            for (let i = 0; i < alpha.length; i++) alpha[i] = rgba[4 * i + 3];
            return {alpha, id: this.editId};
        }

        restore({alpha, id}) {
            const pixels = this.ink.createImageData(this.mask.width, this.mask.height);
            const rgba = pixels.data;
            for (let i = 0; i < alpha.length; i++) {
                if (!alpha[i]) continue;
                rgba[4 * i] = TINT[0];
                rgba[4 * i + 1] = TINT[1];
                rgba[4 * i + 2] = TINT[2];
                rgba[4 * i + 3] = alpha[i];
            }
            this.ink.putImageData(pixels, 0, 0);
            this.editId = id;
            this.repaint();
        }

        commit(before) {
            if (this.undoStack.length === 5) this.undoStack.shift();
            this.undoStack.push(before);
            this.editId = ++this.serial;
            this.events.change();
        }

        undo() {
            if (!this.canUndo || this.interacting) return;
            this.restore(this.undoStack.pop());
            this.events.change();
        }

        replaceMask(image, clean = false, channel = "gray") {
            const {width, height} = this.mask;
            if (image && (image.width !== width || image.height !== height)) {
                throw new Error("Размер выделения не совпадает с размером фото.");
            }
            const before = clean ? null : this.capture();
            this.ink.clearRect(0, 0, width, height);
            this.ink.fillStyle = `rgb(${TINT.join(",")})`;
            if (!image && !clean) {
                this.ink.fillRect(0, 0, width, height);
            } else if (image) {
                this.ink.drawImage(image, 0, 0);
                const pixels = this.ink.getImageData(0, 0, width, height);
                const rgba = pixels.data;
                // Our editor stores coverage in alpha. L8 server masks supply it in gray.
                for (let i = 0; i < rgba.length; i += 4) {
                    if (channel === "gray") rgba[i + 3] = rgba[i];
                    rgba[i] = TINT[0];
                    rgba[i + 1] = TINT[1];
                    rgba[i + 2] = TINT[2];
                }
                this.ink.putImageData(pixels, 0, 0);
            }
            if (clean) {
                this.undoStack.length = 0;
                this.editId = ++this.serial;
            } else {
                this.commit(before);
            }
            this.repaint();
        }

        async png() {
            const {data} = this.ink.getImageData(0, 0, this.mask.width, this.mask.height);
            for (let i = 3; i < data.length; i += 4) {
                if (data[i]) {
                    const blob = await new Promise(resolve => this.mask.toBlob(resolve, "image/png"));
                    if (!blob) throw new Error("Не удалось подготовить маску к загрузке.");
                    return blob;
                }
            }
            return null;
        }

        dab(from, to, width) {
            const ctx = this.ink;
            ctx.globalCompositeOperation = this.tool === "eraser" ? "destination-out" : "source-over";
            ctx.strokeStyle = ctx.fillStyle = `rgb(${TINT.join(",")})`;
            ctx.lineWidth = width;
            ctx.lineCap = "round";
            ctx.beginPath();
            if (from[0] === to[0] && from[1] === to[1]) {
                ctx.arc(to[0], to[1], width / 2, 0, Math.PI * 2);
                ctx.fill();
            } else {
                ctx.moveTo(...from);
                ctx.lineTo(...to);
                ctx.stroke();
            }
            ctx.globalCompositeOperation = "source-over";
            this.repaint();
        }

        resetGesture() {
            if (this.gesture?.kind === "stroke") this.restore(this.gesture.before);
            const ids = [...this.pointers.keys()];
            this.pointers.clear();
            this.gesture = null;
            ids.forEach(id => {
                if (this.viewport.hasPointerCapture?.(id)) this.viewport.releasePointerCapture(id);
            });
        }

        pinch() {
            const [a, b] = this.pointers.values();
            return {center: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], distance: Math.hypot(a[0] - b[0], a[1] - b[1])};
        }

        beginPinch() {
            const {center, distance} = this.pinch();
            this.gesture = {kind: "pinch", distance: Math.max(distance, 1), zoom: this.zoom, anchor: this.nativePoint(center)};
        }

        down(event) {
            if (!this.photo || this.locked || event.button !== 0) return;
            const id = event.pointerId;
            const client = [event.clientX, event.clientY];
            const at = this.nativePoint(client);
            const inPhoto = at[0] >= 0 && at[0] < this.mask.width && at[1] >= 0 && at[1] < this.mask.height;
            const width = Math.max(1, this.brushSize / this.scale);
            this.cursor = null;
            this.pointers.set(id, client);
            try { this.viewport.setPointerCapture?.(id); } catch { /* Pointer already released */ }
            event.preventDefault();
            if (this.pointers.size === 2) {
                // The initial touch of a pinch is not a brush stroke or a selection point.
                if (this.gesture?.kind === "stroke") this.restore(this.gesture.before);
                this.beginPinch();
            } else if (this.pointers.size === 1) {
                if (this.tool === "pan" || !inPhoto) {
                    this.gesture = {kind: "pan", id};
                } else if (pointTools.has(this.tool)) {
                    this.gesture = {kind: "point", id, start: client};
                } else {
                    this.gesture = {kind: "stroke", id, before: this.capture(), last: at, width};
                    this.dab(at, at, width);
                }
            }
            this.events.gesture();
        }

        drag(event) {
            const id = event.pointerId;
            const previous = this.pointers.get(id);
            if (!previous || this.locked) return;
            const client = [event.clientX, event.clientY];
            this.pointers.set(id, client);
            const gesture = this.gesture;
            if (!gesture) return;
            if (gesture.kind === "pinch") {
                const {center, distance} = this.pinch();
                this.setZoom(gesture.zoom * distance / gesture.distance, center, gesture.anchor);
            } else if (gesture.id === id) {
                if (gesture.kind === "pan" || (gesture.kind === "point" && Math.hypot(client[0] - gesture.start[0], client[1] - gesture.start[1]) > 10)) {
                    gesture.kind = "pan";
                    this.move[0] += client[0] - previous[0];
                    this.move[1] += client[1] - previous[1];
                    this.layout();
                } else if (gesture.kind === "stroke") {
                    const bounds = this.canvas.getBoundingClientRect();
                    const samples = event.getCoalescedEvents?.();
                    for (const sample of samples?.length ? samples : [event]) {
                        const next = this.nativePoint([sample.clientX, sample.clientY], bounds);
                        this.dab(gesture.last, next, gesture.width);
                        gesture.last = next;
                    }
                }
            }
        }

        up(event, canceled) {
            const id = event.pointerId;
            if (!this.pointers.delete(id)) return;
            const gesture = this.gesture;
            if (gesture?.kind === "pinch") {
                this.gesture = null;
                if (this.pointers.size >= 2) this.beginPinch();
                if (this.pointers.size === 1) this.gesture = {kind: "pan", id: this.pointers.keys().next().value};
            } else if (gesture?.id === id) {
                this.gesture = null;
                if (gesture.kind === "stroke") {
                    if (canceled) this.restore(gesture.before);
                    else {
                        const at = this.nativePoint([event.clientX, event.clientY]);
                        if (at[0] !== gesture.last[0] || at[1] !== gesture.last[1]) this.dab(gesture.last, at, gesture.width);
                        this.commit(gesture.before);
                    }
                } else if (!canceled && gesture.kind === "point") {
                    const at = this.nativePoint([event.clientX, event.clientY]);
                    if (at[0] >= 0 && at[0] < this.mask.width && at[1] >= 0 && at[1] < this.mask.height) this.point(at);
                }
            }
            this.events.gesture();
        }

        point(at) {
            this.events.point(Math.floor(at[0]), Math.floor(at[1]));
        }

        key(event) {
            if (!this.photo || this.locked || this.interacting || event.altKey || event.metaKey || event.ctrlKey) return;
            const directions = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
            const delta = directions[event.key];
            if (event.key === "+" || event.key === "-") {
                event.preventDefault();
                this.setZoom(this.zoom * (event.key === "+" ? 1.4 : 1 / 1.4));
                return;
            }
            if (this.tool === "pan") {
                if (!delta) return;
                event.preventDefault();
                this.move[0] -= delta[0] * 35;
                this.move[1] -= delta[1] * 35;
                this.layout();
                return;
            }
            if (!delta && event.key !== " " && event.key !== "Enter") return;
            event.preventDefault();
            this.cursor ||= [Math.floor(this.mask.width / 2), Math.floor(this.mask.height / 2)];
            if (delta) {
                const step = event.shiftKey ? 1 : Math.max(1, Math.round(12 / this.scale));
                this.cursor[0] = clamp(this.cursor[0] + delta[0] * step, 0, this.mask.width - 1);
                this.cursor[1] = clamp(this.cursor[1] + delta[1] * step, 0, this.mask.height - 1);
            } else if (!event.repeat && pointTools.has(this.tool)) {
                this.point(this.cursor);
            } else if (!event.repeat) {
                const before = this.capture();
                const at = this.cursor.map(n => n + 0.5);
                this.dab(at, at, Math.max(1, this.brushSize / this.scale));
                this.commit(before);
            }
            this.repaint();
        }
    }

    window.MiniAppCanvas = MaskCanvas;
})();
