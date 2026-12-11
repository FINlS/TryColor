import os
import socket
import subprocess
import sys
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw
import pytest

from app import install_light_model
from app.core.config import TelegramSettings
from app.image_processing import light_model
from app.image_processing.raster import ImageProcessingError


def test_disabled_defaults_and_import_without_optional_runtime(monkeypatch, tmp_path):
    for name in ("LIGHT_MODEL_DIR", "LIGHT_MODEL_DEVICE", "LIGHTING_PREVIEWS_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    settings = TelegramSettings(blob_root=tmp_path, postgres_password="fixture")
    assert settings.light_model_dir is None and settings.light_model_device == "cuda"
    assert settings.lighting_previews_enabled
    subprocess.run(
        [sys.executable, "-B", "-c", (
            "import sys; from app.image_processing.light_model import LocalLightModel; "
            "assert not {'torch', 'diffusers', 'transformers', 'safetensors', 'huggingface_hub', 'accelerate'} "
            "& sys.modules.keys()"
        )],
        check=True,
    )


@pytest.fixture
def tiny_repo(monkeypatch):
    def spec(content):
        return len(content), sha256(content).hexdigest()

    shared = {"LICENSE-MODEL": b"license", "model_index.json": b"{}"}
    cuda = {"unet/diffusion_pytorch_model.fp16.safetensors": b"fp16"}
    cpu = {"unet/diffusion_pytorch_model.safetensors": b"fp32"}
    monkeypatch.setattr(light_model, "_SHARED_FILES", {name: spec(data) for name, data in shared.items()})
    monkeypatch.setattr(light_model, "_WEIGHTS", {
        "cuda": {name: spec(data) for name, data in cuda.items()},
        "cpu": {name: spec(data) for name, data in cpu.items()},
    })
    return shared | cuda


@pytest.fixture
def model_dir(tmp_path, tiny_repo):
    for name, data in tiny_repo.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return tmp_path


def _assert_unavailable(error, private=None):
    assert error.value.code == "lighting_unavailable"
    if private is not None:
        assert str(private) not in str(error.value)


@pytest.mark.parametrize("bad", ["license", "size", "checksum", "unlisted_pickle", "unlisted_code"])
def test_verification_fail_closed(model_dir, bad):
    if bad == "license":
        (model_dir / "LICENSE-MODEL").unlink()
    elif bad == "size":
        (model_dir / "model_index.json").write_bytes(b"too long")
    elif bad == "checksum":
        (model_dir / "model_index.json").write_bytes(b"[]")
    elif bad == "unlisted_pickle":
        (model_dir / "unet" / "diffusion_pytorch_model.bin").touch()
    else:
        (model_dir / "pipeline.py").touch()
    with pytest.raises(ImageProcessingError) as error:
        light_model.verify_install(model_dir, "cuda")
    _assert_unavailable(error, model_dir)


def test_uninstalled_or_wrong_runtime_is_not_available(model_dir, monkeypatch):
    calls = []

    def wrong_version(name):
        calls.append(name)
        return "0"

    monkeypatch.setattr(light_model, "version", wrong_version)
    assert not light_model.LocalLightModel(model_dir / "absent").available
    assert not calls
    model = light_model.LocalLightModel(model_dir)
    assert not model.available
    assert {"torch", "diffusers", "transformers", "safetensors"} <= set(calls)
    with pytest.raises(ImageProcessingError) as error:
        model.predict(Image.new("RGB", (4, 4)))
    _assert_unavailable(error, model_dir)


@pytest.fixture
def fake_pipeline(monkeypatch):
    state = SimpleNamespace(loads=[], calls=[], devices=[], progress=[], error=None, bad=None)

    class Pipe:
        @classmethod
        def from_pretrained(cls, path, **kwargs):
            state.loads.append((Path(path), kwargs))
            if state.error is not None:
                raise state.error
            return cls()

        def set_progress_bar_config(self, *, disable):
            state.progress.append(disable)

        def to(self, device):
            state.devices.append(device)
            return self

        def __call__(self, image, **kwargs):
            state.calls.append((image.size, image.mode, dict(image.info), kwargs))
            w, h = image.size
            data = np.stack([np.full((h, w, 3), value, np.float64) for value in (0.25, 0.5, 0.75)])
            if state.bad == "shape":
                data = data[:, :, :-1]
            if state.bad == "nonfinite":
                data[1, 0, 0, 0] = np.nan
            return SimpleNamespace(prediction=data)

    class Generator:
        def __init__(self, *, device):
            self.device = device

        def manual_seed(self, seed):
            self.seed = seed
            return self

    def check(device):
        torch = SimpleNamespace(Generator=Generator, inference_mode=nullcontext)
        return light_model._Runtime(
            torch, Pipe, "cuda:0" if device == "cuda" else "cpu", "fixture-dtype",
            getattr(state, "torch_version", light_model._TORCH[device][0]),
        )

    monkeypatch.setattr(light_model, "check_runtime", check)
    return state


def test_verified_availability_and_cached_pipeline(model_dir, fake_pipeline, monkeypatch):
    model = light_model.LocalLightModel(model_dir)
    assert model.available and not fake_pipeline.loads
    with pytest.raises(AttributeError):
        model.available = False
    assert model.fingerprint == light_model.LocalLightModel(model_dir / "absent").fingerprint
    assert model.fingerprint != light_model.LocalLightModel(model_dir, device="cpu").fingerprint
    image = Image.new("RGB", (1000, 613))
    image.info["comment"] = b"private fixture"
    outputs = model.predict(image)
    for array, value in zip(outputs, (0.25, 0.5, 0.75), strict=True):
        assert array.shape == (471, 768, 3) and array.dtype == np.float32
        assert np.all(array == value)  # The already-linear predictions are not gamma transformed.
    assert fake_pipeline.loads == [(model_dir, {
        "local_files_only": True, "trust_remote_code": False, "use_safetensors": True,
        "low_cpu_mem_usage": True, "variant": "fp16", "dtype": "fixture-dtype",
    })]
    assert fake_pipeline.devices == ["cuda:0"] and fake_pipeline.progress == [True]
    monkeypatch.setattr(light_model, "model_inventory", lambda *a, **k: pytest.fail("should not rescan"))
    small = model.predict(Image.new("L", (11, 23)))
    assert small[0].shape == (23, 11, 3)
    ((size, mode, info, options), (_, _, _, warm)) = fake_pipeline.calls
    assert (size, mode, info) == ((768, 471), "RGB", {})
    generator = options.pop("generator")
    assert generator.device == "cuda:0" and generator.seed == warm["generator"].seed == 0
    assert generator is not warm["generator"]
    assert options == {
        "num_inference_steps": 4, "ensemble_size": 1, "batch_size": 1, "processing_resolution": 0,
        "match_input_resolution": False, "output_type": "np",
    }


def test_cpu_requires_only_official_fp32_variant(model_dir, fake_pipeline):
    assert not light_model.LocalLightModel(model_dir, device="cpu").available
    (model_dir / next(iter(light_model._WEIGHTS["cuda"]))).unlink()
    (model_dir / next(iter(light_model._WEIGHTS["cpu"]))).write_bytes(b"fp32")
    assert not light_model.LocalLightModel(model_dir).available
    model = light_model.LocalLightModel(model_dir, device="cpu")
    assert model.available
    model.predict(Image.new("RGB", (24, 40)))
    assert fake_pipeline.devices == ["cpu"] and fake_pipeline.loads[0][1]["variant"] is None


def test_fingerprint_covers_weights_seed_and_resolution(model_dir, fake_pipeline, monkeypatch):
    def fingerprint():
        return light_model.LocalLightModel(model_dir).fingerprint

    original = fingerprint()
    monkeypatch.setattr(light_model, "_SEED", 27)
    new_seed = fingerprint()
    assert new_seed != original
    monkeypatch.setattr(light_model, "_MAX_SIDE", 256)
    new_limit = fingerprint()
    assert new_limit != new_seed
    name = next(iter(light_model._WEIGHTS["cuda"]))
    monkeypatch.setitem(light_model._WEIGHTS["cuda"], name, (4, "0" * 64))
    assert fingerprint() != new_limit


def test_fingerprint_distinguishes_cuda_builds(model_dir, fake_pipeline):
    cu126 = light_model.LocalLightModel(model_dir)
    fake_pipeline.torch_version = "2.14.1+cu130"
    cu130 = light_model.LocalLightModel(model_dir)
    assert cu126.available and cu130.available
    assert cu126.fingerprint != cu130.fingerprint


@pytest.mark.parametrize("bad", ["changed_file", "loader_error", "shape", "nonfinite"])
def test_predict_hides_internal_errors(model_dir, fake_pipeline, bad):
    model = light_model.LocalLightModel(model_dir)
    assert model.available
    if bad == "changed_file":
        (model_dir / "model_index.json").write_bytes(b"unverified")
    if bad == "loader_error":
        fake_pipeline.error = OSError(f"{model_dir}: private information")
    fake_pipeline.bad = bad
    with pytest.raises(ImageProcessingError) as error:
        model.predict(Image.new("RGB", (24, 40)))
    _assert_unavailable(error, model_dir)
    assert "private information" not in str(error.value)
    assert error.value.__suppress_context__
    assert model.available == (bad not in {"changed_file", "loader_error"})
    if bad == "changed_file":
        assert not fake_pipeline.loads


def test_installer_checks_runtime_before_any_download(tmp_path, monkeypatch):
    def unavailable(device):
        raise ImageProcessingError("lighting_unavailable", "Fixture runtime unavailable.")

    monkeypatch.setattr(install_light_model, "check_runtime", unavailable)
    monkeypatch.setattr(install_light_model, "urlopen", lambda *a, **k: pytest.fail("unexpected network"))
    with pytest.raises(ImageProcessingError) as error:
        install_light_model._install(tmp_path / "dedicated", "cuda")
    _assert_unavailable(error)
    assert not list(tmp_path.iterdir())


def test_installer_downloads_only_selected_files_and_reuses_verified_install(tmp_path, tiny_repo, monkeypatch):
    requested = []

    def fake_urlopen(url, *, timeout):
        requested.append(url)
        name = "LICENSE-MODEL" if url == light_model.LICENSE_URL else url.removeprefix(light_model.MODEL_URL)
        return BytesIO(tiny_repo[name])

    monkeypatch.setattr(install_light_model, "check_runtime", lambda device: None)
    monkeypatch.setattr(install_light_model, "urlopen", fake_urlopen)
    install_light_model._install(tmp_path, "cuda")
    assert set(light_model.verify_install(tmp_path, "cuda")) == set(tiny_repo)
    assert requested == [
        light_model.LICENSE_URL,
        *(light_model.MODEL_URL + name for name in tiny_repo if name != "LICENSE-MODEL"),
    ]
    requested.clear()
    install_light_model._install(tmp_path, "cuda")
    assert not requested


@pytest.mark.parametrize("download", [b"licens", b"license with trailing data", b"mismatch"])
def test_installer_rejects_corruption_without_leaving_downloads(tmp_path, tiny_repo, monkeypatch, download):
    monkeypatch.setattr(install_light_model, "check_runtime", lambda device: None)
    monkeypatch.setattr(install_light_model, "urlopen", lambda *a, **k: BytesIO(download))
    with pytest.raises(ImageProcessingError) as error:
        install_light_model._install(tmp_path, "cuda")
    _assert_unavailable(error, tmp_path)
    assert not list(tmp_path.iterdir())


def test_real_model_runs_offline(monkeypatch):
    if not (directory := os.getenv("TEST_LIGHT_MODEL_DIR")):
        pytest.skip("TEST_LIGHT_MODEL_DIR must point to a verified local model")
    device = os.getenv("TEST_LIGHT_MODEL_DEVICE", "cuda")
    attempts = []

    def no_network(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Network access during local inference")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)

    image = Image.new("RGB", (1024, 1000), (205, 198, 175))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 100, 620, 974), fill=(84, 79, 76))
    draw.rectangle((651, 459, 950, 790), fill=(229, 229, 218))
    started = perf_counter()
    model = light_model.LocalLightModel(Path(directory), device=device)
    assert model.available, "Local lighting preflight failed; run the offline installer --check."
    verified = perf_counter()
    first = model.predict(image)
    loaded = perf_counter()
    second = model.predict(image)
    warm = perf_counter() - loaded
    assert not attempts
    for output in (*first, *second):
        assert output.shape == (750, 768, 3) and output.dtype == np.float32
        assert np.isfinite(output).all() and 0 <= output.min() <= output.max() <= 1
    import psutil

    peak_wset = getattr(psutil.Process().memory_info(), "peak_wset", None)
    peak = f", peak process working set {peak_wset / 1024**3:.2f} GiB" if peak_wset is not None else ""
    if device == "cuda":
        import torch

        peak += f", CUDA reserved peak {torch.cuda.max_memory_reserved(0) / 1024**3:.2f} GiB"
    print(f"{device}: runtime/file preflight {verified - started:.2f}s, "
          f"cold {loaded - verified:.2f}s, warm {warm:.2f}s{peak}")
