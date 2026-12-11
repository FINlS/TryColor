import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter

import numpy as np
from PIL import Image, ImageDraw
import pytest

from app import install_smart_mask
from app.image_processing.core import ImageProcessingError
from app.image_processing.smart_mask import MODEL_BACKENDS, MODEL_FILES, SmartSegmenter, _clean_mask, _pick_mask, checked_weights


def test_best_mask_prioritizes_hints_and_undoes_padding():
    logits = np.full((3, 256, 256), -1, dtype=np.float32)
    logits[0, :128] = 1
    logits[1, :128, :128] = 1
    logits[2, 128:, :128] = 1  # Only in padding.
    mask = _pick_mask([0.99, 0.6, 0.95], logits, (100, 50), (1024, 512), ((25, 25, 1), (80, 25, 0)))
    assert mask.mode == "L" and mask.size == (100, 50)
    assert mask.getpixel((25, 25)) == 255 and mask.getpixel((80, 25)) == 0


def test_invalid_model_files_and_missing_runtime_are_recoverable(tmp_path):
    name = next(iter(MODEL_FILES))
    (tmp_path / name).write_bytes(b"incorrect model")
    with pytest.raises(ValueError, match="checksum"):
        checked_weights(tmp_path, name)
    segmenter = SmartSegmenter(tmp_path)
    with pytest.raises(ImageProcessingError) as error:
        segmenter.predict(Image.new("RGB", (12, 10)), "private-key", ((3, 3, 1),))
    assert error.value.code == "smart_unavailable"


def test_default_cleanup_preserves_holes_thin_edges_and_hinted_parts():
    mask = np.zeros((50, 70), dtype=bool)
    mask[5:30, 5:30] = True
    mask[10:12, 10:12] = False  # Genuine hole.
    mask[10, 30:39] = True  # Thin connected extension.
    mask[25:35, 45:55] = True  # Significant separate part.
    mask[45, 55] = mask[45, 64] = True  # Hinted part and unhinted speck.
    cleaned = _clean_mask(mask, ((8, 8, 1), (55, 45, 1)))
    expected = mask.copy()
    expected[45, 64] = False
    np.testing.assert_array_equal(cleaned, expected)


def test_fill_small_holes_never_fills_exterior_large_or_negative_hint_regions():
    mask = np.ones((80, 80), dtype=bool)
    mask[:3, 10] = False  # Exterior notch, small enough to fill if it were enclosed.
    mask[0, 20] = mask[1, 21] = mask[2, 22] = False  # Diagonal exterior connection.
    mask[10:12, 10:12] = False  # Fillable hole.
    mask[20:22, 20:22] = False  # Small but protected by a negative hint.
    mask[40:50, 40:50] = False  # Too large.
    hints = ((8, 8, 1), (20, 21, 0))
    np.testing.assert_array_equal(_clean_mask(mask, hints), mask)
    expected = mask.copy()
    expected[10:12, 10:12] = True
    np.testing.assert_array_equal(_clean_mask(mask, hints, fill_small_holes=True), expected)


def test_vit_b_does_not_use_slimsam_files_and_checks_selected_weights(tmp_path):
    name = next(iter(MODEL_FILES))
    (tmp_path / name).write_bytes(b"slimsam root")
    with pytest.raises(FileNotFoundError):
        checked_weights(tmp_path, name, backend="sam-vit-b")
    (tmp_path / "sam-vit-b").mkdir()
    (tmp_path / "sam-vit-b" / name).write_bytes(b"bad vit-b")
    with pytest.raises(ValueError, match="checksum"):
        checked_weights(tmp_path, name, backend="sam-vit-b")
    with pytest.raises(ValueError, match="Unknown smart mask backend"):
        SmartSegmenter(tmp_path, backend="unrecognized")


@pytest.mark.parametrize("download", [b"different", b"short", b"good-onnx-extra"])
def test_installer_rejects_wrong_digest_and_lengths(tmp_path, monkeypatch, download):
    name = next(iter(MODEL_FILES))
    model = b"good-onnx"
    url = "https://pinned.invalid/"
    monkeypatch.setitem(MODEL_BACKENDS, "sam-vit-b", (url, {name: (len(model), sha256(model).hexdigest())}))
    requested = []

    def open_model(requested_url, *, timeout):
        requested.append(requested_url)
        return BytesIO(download)

    monkeypatch.setattr(install_smart_mask, "urlopen", open_model)
    (tmp_path / name).write_bytes(b"untouched default")
    with pytest.raises(SystemExit, match="Could not verify"):
        install_smart_mask._install(tmp_path, "sam-vit-b")
    assert requested == [url + name]
    assert not list((tmp_path / "sam-vit-b").iterdir())
    assert (tmp_path / name).read_bytes() == b"untouched default"


def test_installer_skips_verified_cache(tmp_path, monkeypatch):
    name = next(iter(MODEL_FILES))
    model = b"good-onnx"
    monkeypatch.setitem(MODEL_BACKENDS, "sam-vit-b", ("https://pinned.invalid/", {name: (len(model), sha256(model).hexdigest())}))
    monkeypatch.setattr(install_smart_mask, "urlopen", lambda *a, **k: BytesIO(model))
    install_smart_mask._install(tmp_path, "sam-vit-b")
    assert checked_weights(tmp_path, name, backend="sam-vit-b") == model
    monkeypatch.setattr(install_smart_mask, "urlopen", lambda *a, **k: pytest.fail("verified cache should not download"))
    install_smart_mask._install(tmp_path, "sam-vit-b")


@pytest.mark.parametrize(("backend", "env"), [("slimsam", "TEST_SMART_MASK_DIR"), ("sam-vit-b", "TEST_SAM_VIT_B_DIR")])
def test_real_backend_predicts_at_native_resolution(backend, env):
    if not (directory := os.getenv(env)):
        pytest.skip(f"{env} must point to the pinned local model directory")
    image = Image.new("RGB", (320, 192), (205, 198, 175))
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 44, 229, 159), fill=(69, 95, 127))
    draw.rectangle((113, 56, 216, 147), fill=(94, 126, 158))
    segmenter = SmartSegmenter(Path(directory), backend=backend)
    start = perf_counter()
    first = segmenter.predict(image, "fixture", ((165, 95, 1),))
    cold = perf_counter() - start
    cache = segmenter.cache
    start = perf_counter()
    refined = segmenter.predict(image, "fixture", ((165, 95, 1), (275, 93, 0)))
    cached = perf_counter() - start
    assert refined.size == first.size == image.size
    assert refined.getpixel((165, 95)) == 255 and refined.getpixel((275, 93)) == 0
    assert segmenter.cache is cache
    target = np.zeros((image.height, image.width), dtype=bool)
    target[44:160, 100:230] = True
    predicted = np.asarray(refined) > 0
    iou = np.count_nonzero(target & predicted) / np.count_nonzero(target | predicted)
    print(f"{backend}: cold {cold:.2f}s, cached refinement {cached:.3f}s, synthetic outer rectangle IoU {iou:.3f}")
