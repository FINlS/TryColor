"""Short-lived, owner-bound rendered previews; lighting maps are never retained."""

from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

import cv2
from PIL import Image

from app.image_processing.core import PaintFinish
from app.image_processing.lighting import LIGHTING_VERSION, EnhancedMode

from .project_media import LightingInputs


def recipe_fingerprint(model=None):
    return f"{LIGHTING_VERSION}:opencv-{cv2.__version__}" + (f":{model.fingerprint}" if model is not None else "")


def open_work_png(data):
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        return image.copy()


@dataclass(frozen=True, slots=True)
class LightingRecipe:
    revision: UUID
    surface: UUID
    version: int
    hex: str
    finish: PaintFinish
    mode: EnhancedMode
    references: tuple[UUID, ...]
    fingerprint: str
    light_point: tuple[int, int] | None = None
    glare: tuple[int, int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class LightingPreview:
    owner: UUID
    recipe: LightingRecipe
    inputs: LightingInputs
    accepted: tuple[UUID, ...]
    status: str
    warnings: tuple[str, ...]
    png: bytes


class LightingPreviewCache:
    def __init__(self, *, ttl=300, budget=48 * 1024**2, max_entries=24):
        self._entries: OrderedDict[UUID, tuple[float, LightingPreview]] = OrderedDict()
        self._bytes = 0
        self._ttl, self._budget, self._max_entries = ttl, budget, max_entries
        self._lock = Lock()

    def _discard_oldest(self):
        _, (_, preview) = self._entries.popitem(last=False)
        self._bytes -= len(preview.png)

    def _expire(self, now):
        while self._entries and next(iter(self._entries.values()))[0] <= now:
            self._discard_oldest()

    def put(self, preview):
        if len(preview.png) > self._budget:
            raise ValueError("Preview exceeds the lighting cache size")
        with self._lock:
            now = monotonic()
            self._expire(now)
            while self._bytes + len(preview.png) > self._budget or len(self._entries) >= self._max_entries:
                self._discard_oldest()
            key = uuid4()
            self._entries[key] = (now + self._ttl, preview)
            self._bytes += len(preview.png)
            return key

    def get(self, key, owner):
        with self._lock:
            self._expire(monotonic())
            entry = self._entries.get(key)
            return entry[1] if entry is not None and entry[1].owner == owner else None
