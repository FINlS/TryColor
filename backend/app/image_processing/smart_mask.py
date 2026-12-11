"""Offline point-prompt segmentation using pinned, split SAM ONNX exports."""

from hashlib import sha256
from pathlib import Path
from time import monotonic

import cv2
import numpy as np
from PIL import Image

from .core import ImageProcessingError, _point, _work_image

DEFAULT_BACKEND = "slimsam"
MODEL_URL = "https://huggingface.co/Xenova/slimsam-77-uniform/resolve/5850ab45f587c112167512ffef949107115e26a0/onnx/"
_ENCODER = "vision_encoder_quantized.onnx"
_DECODER = "prompt_encoder_mask_decoder_quantized.onnx"
MODEL_FILES = {
    _ENCODER: (8882165, "cce23c7b2e5d4f330932738fb67ba518e04b0d99ccdd1cccd22a7da4e01f2971"),
    _DECODER: (4903810, "cb90b279f549d2cab7fd6e20c38522438c65d84bdcca3d2a764cff7d857fdce2"),
}
MODEL_BACKENDS = {
    DEFAULT_BACKEND: (MODEL_URL, MODEL_FILES),
    # Size and SHA-256 from the LFS metadata for this specific revision.
    "sam-vit-b": (
        "https://huggingface.co/Xenova/sam-vit-base/resolve/e9ff25bcbb89d0be0758fcdf28e91193bb7eb6e9/onnx/",
        {
            _ENCODER: (101088469, "d9d7bca3b256ab71b3b7cdc35839983bc8ebaf68ea9022f15805ac43955cd247"),
            _DECODER: MODEL_FILES[_DECODER],  # Identical decoder in both pinned exports.
        },
    ),
}
MAX_POINTS = 8
_SIZE = 1024
_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def model_directory(directory: Path, backend: str) -> Path:
    # Keep existing SlimSAM installations in place, and don't overwrite them with ViT-B.
    return directory if backend == DEFAULT_BACKEND else directory / backend


def checked_weights(path: Path, name: str, *, backend: str = DEFAULT_BACKEND) -> bytes:
    size, digest = MODEL_BACKENDS[backend][1][name]
    with (model_directory(path, backend) / name).open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise ValueError("Model checksum mismatch")
    return data


class SmartSegmenter:
    def __init__(self, directory: Path, *, backend: str = DEFAULT_BACKEND):
        if backend not in MODEL_BACKENDS:
            raise ValueError(f"Unknown smart mask backend: {backend!r}")
        self.directory = directory
        self._backend = backend
        self.sessions = None
        self.cache = None

    def _load(self):
        if self.sessions is None:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            self.sessions = tuple(
                ort.InferenceSession(checked_weights(self.directory, name, backend=self._backend), options,
                                     providers=["CPUExecutionProvider"])
                for name in (_ENCODER, _DECODER)
            )
        return self.sessions

    def _encode(self, encoder, image, cache_key):
        now = monotonic()
        if self.cache is not None and self.cache[0] == cache_key and now < self.cache[1]:
            return self.cache[2:]
        self.cache = None
        width, height = image.size
        scale = _SIZE / max(width, height)
        w, h = max(1, int(width * scale + 0.5)), max(1, int(height * scale + 0.5))
        pixels = np.asarray(image.resize((w, h), Image.Resampling.BILINEAR), dtype=np.float32)
        tensor = np.zeros((1, 3, _SIZE, _SIZE), dtype=np.float32)
        tensor[0, :, :h, :w] = ((pixels / 255 - _MEAN) / _STD).transpose(2, 0, 1)
        embedding, position = encoder.run(None, {"pixel_values": tensor})
        self.cache = (cache_key, monotonic() + 300, embedding, position, w, h)
        return embedding, position, w, h

    def predict(
        self, image: Image.Image, cache_key, hints: tuple[tuple[int, int, int], ...], *, fill_small_holes: bool = False,
    ) -> Image.Image:
        """Return an L8 binary mask, with small enclosed holes filled only on request."""
        _work_image(image)
        if (not 1 <= len(hints) <= MAX_POINTS or not any(label == 1 for _, _, label in hints)
                or any(label not in (0, 1) for _, _, label in hints)):
            raise ImageProcessingError("invalid_point", "Select at least one foreground point.")
        points = [_point((x, y), image.size) for x, y, _ in hints]
        try:
            encoder, decoder = self._load()
            embedding, position, w, h = self._encode(encoder, image, cache_key)
            scaled = [(x * w / image.width, y * h / image.height) for x, y in points]
            scores, logits = decoder.run(None, {
                "image_embeddings": embedding, "image_positional_embeddings": position,
                "input_points": np.array([[scaled]], dtype=np.float32),
                "input_labels": np.array([[[label for _, _, label in hints]]], dtype=np.int64),
            })
            return _pick_mask(scores[0, 0], logits[0, 0], image.size, (w, h), hints,
                              fill_small_holes=fill_small_holes)
        except ImageProcessingError:
            raise
        except Exception:
            raise ImageProcessingError("smart_unavailable", "Local segmentation is unavailable.") from None


def _clean_mask(mask, hints, *, fill_small_holes=False):
    _, components, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    areas = stats[:, cv2.CC_STAT_AREA]
    largest = areas[1:].max(initial=0)
    # Keep substantial disconnected parts as well as any part with a positive hint.
    keep = areas > min(32, max(2, largest // 500))
    keep[1:] |= areas[1:] == largest
    for x, y, label in hints:
        if label:
            keep[components[y, x]] = True
    keep[0] = False
    mask = keep[components]

    if fill_small_holes:
        _, background, stats, _ = cv2.connectedComponentsWithStats((~mask).astype(np.uint8), connectivity=8)
        fill = stats[:, cv2.CC_STAT_AREA] <= min(64, max(1, mask.sum() // 100))
        fill[0] = False
        # Even a diagonal path to the image border makes a region exterior, not a hole.
        fill[background[0, :]] = fill[background[-1, :]] = False
        fill[background[:, 0]] = fill[background[:, -1]] = False
        for x, y, label in hints:
            if not label:
                fill[background[y, x]] = False
        mask |= fill[background]
    return mask


def _pick_mask(scores, logits, size, resized, hints, *, fill_small_holes=False):
    width, height = resized
    best = None
    best_rank = (-1, -float("inf"))
    for score, output in zip(scores, logits, strict=True):
        if not np.isfinite(score) or not np.isfinite(output).all():
            continue
        # Undo SAM's square padding before restoring original pixel coordinates.
        cropped = cv2.resize(output, (_SIZE, _SIZE), interpolation=cv2.INTER_LINEAR)[:height, :width]
        mask = cv2.resize(cropped, size, interpolation=cv2.INTER_LINEAR) > 0
        if not np.any(mask) or not any(mask[y, x] for x, y, label in hints if label):
            continue
        rank = (sum(bool(mask[y, x]) == bool(label) for x, y, label in hints), float(score))
        if rank > best_rank:
            best_rank, best = rank, mask
    if best is None:
        raise ImageProcessingError("smart_empty", "The model did not produce a usable mask.")
    return Image.fromarray(_clean_mask(best, hints, fill_small_holes=fill_small_holes).astype(np.uint8) * 255)
