"""Optional, local-only Marigold IID Lighting v1-1 adapter."""

import logging
import os
import stat
from dataclasses import dataclass
from hashlib import file_digest, sha256
from importlib.metadata import PackageNotFoundError, version
from json import dumps
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, __version__ as pillow_version

from .raster import ImageProcessingError

MODEL_ID = "prs-eth/marigold-iid-lighting-v1-1"
MODEL_REVISION = "08c3930bb641abf786ba44ce92547507ebefbc16"
MODEL_URL = f"https://huggingface.co/{MODEL_ID}/resolve/{MODEL_REVISION}/"
# The pinned model card links to Stability AI's now inaccessible SD2 repository.
# This is the November 2022 SD2 license, preserved in a pinned community mirror.
LICENSE_URL = (
    "https://huggingface.co/sd2-community/stable-diffusion-2/resolve/"
    "2511124fabf8bf30c0ca9dccd9729e7f0f2fa669/LICENSE-MODEL"
)
_SHARED_FILES = {
    "LICENSE-MODEL": (14206, "e514164be7f2ca2c0fb39e7283b01ab4a06d802837eaf171aa4645cfd7ee1157"),
    "README.md": (6501, "431d75f76c4089344c9d7b49951d208f4fe5774e61038f434157b779341aab30"),
    "model_index.json": (857, "f23f8eeb8fd4a6cd70cfc3d62dee4375d38dac0220e13ceff26f5f976c6f0d41"),
    "scheduler/scheduler_config.json": (533, "506414f187b3d1e96d8b3e121bca0e35158ece49b76b34d22dd756ca6332bd76"),
    "text_encoder/config.json": (633, "6b34b0bf6cff02e2afe88145740ef5e0316caf7add8307c8ec0b021a7923cc42"),
    "tokenizer/merges.txt": (524619, "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a"),
    "tokenizer/special_tokens_map.json": (460, "f118ab3a983206e4f32583448de6bd6aae4ee21869135cef1f5848a753cdaab6"),
    "tokenizer/tokenizer_config.json": (855, "516314ccab66918d7cb647480ac27abd3520d14e1e5825aac99f50c851c16071"),
    "tokenizer/vocab.json": (1059962, "e089ad92ba36837a0d31433e555c8f45fe601ab5c221d4f607ded32d9f7a4349"),
    "unet/config.json": (1954, "9073c69ca6dd9868a6f013501bc7ae876ff97c8e4d48c5ce393029f61d95d6b7"),
    "vae/config.json": (711, "52dbd493c4a9bd8d46867790f61f0bc4bc441d509ada5e07ce6c1c81c3c89da5"),
}
# The model repo's pinned LFS metadata gives the exact binary sizes and SHA-256 hashes.
_WEIGHTS = {
    "cuda": {
        "text_encoder/model.fp16.safetensors": (
            680820392, "bc1827c465450322616f06dea41596eac7d493f4e95904dcb51f0fc745c4e13f",
        ),
        "unet/diffusion_pytorch_model.fp16.safetensors": (
            1732019968, "8c2e8da73793181f87c9c7a752a939d6f6834104e9854bf1c53c6b37de3594d9",
        ),
        "vae/diffusion_pytorch_model.fp16.safetensors": (
            167335342, "3e4c08995484ee61270175e9e7a072b66a6e4eeb5f0c266667fe1f45b90daf9a",
        ),
    },
    "cpu": {
        "text_encoder/model.safetensors": (
            1361597016, "1e4aa519f64dc6386f88221a66c106a09fa027b47a20cc0e126687695f2a6669",
        ),
        "unet/diffusion_pytorch_model.safetensors": (
            3463956960, "c753aab3eae26ccbfa2ce56f705cdba73df913e33efec29752f3a3c2ddb6e1cb",
        ),
        "vae/diffusion_pytorch_model.safetensors": (
            334643276, "a1d993488569e928462932c8c38a0760b874d166399b14414135bd9c42df5815",
        ),
    },
}
_TORCH = {"cuda": ("2.14.1+cu126", "2.14.1+cu130"), "cpu": ("2.14.1+cpu",)}
_PACKAGES = {
    "diffusers": "0.43.0", "transformers": "5.23.0", "huggingface-hub": "1.32.0",
    "accelerate": "1.12.0", "safetensors": "0.8.0", "tokenizers": "0.23.1", "psutil": "7.2.2",
}
_MAX_SIDE, _STEPS, _SEED = 768, 4, 0
_GIB = 1024**3
_MEMORY_GIB = {"cuda": 6, "cpu": 12}
_UNAVAILABLE = "Local lighting analysis is unavailable."
_INSTALL_INVALID = "Local lighting model files are incomplete or failed verification."


def _unavailable(message: str = _UNAVAILABLE) -> ImageProcessingError:
    return ImageProcessingError("lighting_unavailable", message)


def model_files(device: str) -> dict[str, tuple[int, str]]:
    if device not in _WEIGHTS:
        raise _unavailable("Unsupported local lighting device.")
    return _SHARED_FILES | _WEIGHTS[device]


def _signature(entry: os.stat_result) -> tuple[int, ...]:
    return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


def model_inventory(
    directory: Path, files: dict[str, tuple[int, str]], *, incomplete: bool = False,
) -> dict[str, tuple[int, ...]]:
    """Do not allow links or extra files which a library might try to load."""
    def checked_stat(path: Path) -> os.stat_result:
        entry = path.lstat()
        if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise _unavailable(_INSTALL_INVALID)
        return entry

    parents = {Path(name).parent.as_posix() for name in files}
    inventory = {}
    try:
        if not stat.S_ISDIR(checked_stat(directory).st_mode):
            raise _unavailable(_INSTALL_INVALID)
        pending = [directory]
        while pending:
            for path in pending.pop().iterdir():
                name = path.relative_to(directory).as_posix()
                entry = checked_stat(path)
                if name in parents and stat.S_ISDIR(entry.st_mode):
                    pending.append(path)
                elif name in files and stat.S_ISREG(entry.st_mode):
                    inventory[name] = _signature(entry)
                else:
                    raise _unavailable(_INSTALL_INVALID)
    except OSError:
        raise _unavailable(_INSTALL_INVALID) from None
    if not incomplete and inventory.keys() != files.keys():
        raise _unavailable(_INSTALL_INVALID)
    return inventory


def matches_model_file(path: Path, spec: tuple[int, str], signature: tuple[int, ...]) -> bool:
    size, digest = spec
    if signature[2] != size:
        return False
    with path.open("rb") as stream:
        opened = _signature(os.fstat(stream.fileno()))
        # Windows can report different ctime values for an open handle and lstat.
        if opened[:4] != signature[:4]:
            return False
        return (file_digest(stream, "sha256").hexdigest() == digest
                and _signature(os.fstat(stream.fileno())) == opened
                and _signature(path.lstat()) == signature)


def verify_install(directory: Path, device: str) -> dict[str, tuple[int, ...]]:
    files = model_files(device)
    inventory = model_inventory(directory, files)
    try:
        if all(matches_model_file(directory / name, spec, inventory[name]) for name, spec in files.items()):
            return inventory
    except (OSError, ValueError):
        pass
    raise _unavailable(_INSTALL_INVALID)


@dataclass(frozen=True, slots=True)
class _Runtime:
    torch: Any
    pipeline_class: Any
    target: str
    dtype: Any
    torch_version: str


def check_runtime(device: str) -> _Runtime:
    """Check exact packages, native imports, memory and a device kernel without any weights."""
    if device not in _TORCH:
        raise _unavailable("Unsupported local lighting device.")
    try:
        try:
            torch_version = version("torch")
        except PackageNotFoundError:
            torch_version = ""
        missing = [] if torch_version in _TORCH[device] else ["torch (" + " or ".join(_TORCH[device]) + ")"]
        for name, expected in _PACKAGES.items():
            try:
                if version(name) == expected:
                    continue
            except PackageNotFoundError:
                pass
            missing.append(f"{name}=={expected}")
        if missing:
            raise _unavailable("Install the exact optional runtime packages: " + ", ".join(missing) + ".")

        # This optional runtime shares no Hub clients with the rest of the bot.
        os.environ["HF_HUB_OFFLINE"] = os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        from huggingface_hub import constants as hub_constants

        hub_constants.HF_HUB_OFFLINE = hub_constants.HF_HUB_DISABLE_TELEMETRY = True

        import psutil
        import torch
        from diffusers.utils import logging as diffusers_logging
        from transformers.utils import logging as transformers_logging

        # Upstream loader diagnostics can include absolute filenames. Keep those out of bot logs.
        for library_logging in (diffusers_logging, transformers_logging):
            library_logging.set_verbosity(logging.CRITICAL + 1)
            library_logging.disable_progress_bar()
        for name in ("huggingface_hub", "accelerate"):
            logging.getLogger(name).setLevel(logging.CRITICAL + 1)

        if psutil.virtual_memory().available < _MEMORY_GIB[device] * _GIB:
            raise _unavailable(f"Local lighting requires at least {_MEMORY_GIB[device]} GiB available system RAM.")
        target, dtype = "cpu", torch.float32
        if device == "cuda":
            if not torch.cuda.is_available():
                raise _unavailable("The pinned Torch CUDA runtime could not initialize a CUDA device.")
            if torch.cuda.mem_get_info(0)[0] < _MEMORY_GIB[device] * _GIB:
                raise _unavailable(f"Local lighting requires at least {_MEMORY_GIB[device]} GiB available CUDA memory.")
            target, dtype = "cuda:0", torch.float16
        from diffusers import MarigoldIntrinsicsPipeline
        from safetensors.torch import load_file

        # Attribute access also checks Diffusers' lazy dependency gates.
        if not callable(MarigoldIntrinsicsPipeline.from_pretrained) or not callable(load_file):
            raise _unavailable("The optional lighting runtime could not load.")

        with torch.inference_mode():
            probe = torch.ones((1, 1, 8, 8), device=target, dtype=dtype)
            output = torch.nn.functional.conv2d(probe, probe[:, :, :3, :3]).cpu().float().numpy()
            if not np.all(output == 9):
                raise _unavailable("The local lighting runtime device check failed.")
        return _Runtime(torch, MarigoldIntrinsicsPipeline, target, dtype, torch_version)
    except ImageProcessingError:
        raise
    except Exception:
        raise _unavailable("The optional lighting runtime could not load or execute.") from None


class LocalLightModel:
    """Create once before serving requests. The caller serializes inference on this instance."""

    def __init__(self, directory: Path, *, device: str = "cuda") -> None:
        self._directory = directory.absolute()
        self._device = device
        self._pipeline = None
        self._runtime = None
        files = model_files(device)
        self._variant = "fp16" if device == "cuda" else None  # official unsuffixed weights are FP32
        try:
            # Try the cheap inventory check before importing optional dependencies; stream hashes only once.
            model_inventory(self._directory, files)
            runtime = check_runtime(device)
            self._verified = verify_install(self._directory, device)
            self._runtime = runtime
        except ImageProcessingError:
            pass
        recipe = {
            "model": MODEL_ID, "revision": MODEL_REVISION, "files": files,
            "device": device, "variant": self._variant or "fp32",
            "torch": self._runtime.torch_version if self._runtime is not None else _TORCH[device][0],
            "packages": _PACKAGES,
            "numpy": np.__version__, "pillow": pillow_version,
            "preprocess": "rgb-srgb-bilinear-half-up-no-upscale-v1", "max_side": _MAX_SIDE,
            "seed": _SEED, "steps": _STEPS, "ensemble": 1, "output": "linear-albedo-shading-residual-hwc",
        }
        self._fingerprint = sha256(dumps(recipe, sort_keys=True).encode("ascii")).hexdigest()

    @property
    def available(self) -> bool:
        return self._runtime is not None

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    def _load(self, runtime: _Runtime):
        if self._pipeline is None:
            try:
                if model_inventory(self._directory, model_files(self._device)) != self._verified:
                    raise _unavailable(_INSTALL_INVALID)
                pipe = runtime.pipeline_class.from_pretrained(
                    str(self._directory), local_files_only=True, trust_remote_code=False, use_safetensors=True,
                    low_cpu_mem_usage=True, variant=self._variant, dtype=runtime.dtype,
                )
                pipe.set_progress_bar_config(disable=True)
                self._pipeline = pipe.to(runtime.target)
            except Exception:
                self._runtime = None
                raise _unavailable() from None
        return self._pipeline

    def predict(self, image: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return aligned linear RGB albedo, shading, residual at the bounded input size."""
        runtime = self._runtime
        if runtime is None:
            raise _unavailable()
        try:
            w, h = image.size
            if min(w, h) < 1:
                raise ValueError
            side = max(w, h)
            prepared = image.convert("RGB")
            if side > _MAX_SIDE:
                w, h = (max(1, (axis * _MAX_SIDE + side // 2) // side) for axis in (w, h))
                prepared = prepared.resize((w, h), Image.Resampling.BILINEAR)
            prepared.info.clear()

            pipe = self._load(runtime)
            with runtime.torch.inference_mode():
                generator = runtime.torch.Generator(device=runtime.target).manual_seed(_SEED)
                outputs = pipe(
                    prepared, generator=generator, num_inference_steps=_STEPS, ensemble_size=1, batch_size=1,
                    processing_resolution=0, match_input_resolution=False, output_type="np",
                ).prediction
            # The pinned config defines the prediction order and all three spaces as already linear.
            prediction = np.ascontiguousarray(outputs, dtype=np.float32)
            if prediction.shape != (3, h, w, 3) or not np.isfinite(prediction).all():
                raise ValueError
            return prediction[0], prediction[1], prediction[2]
        except Exception:
            raise _unavailable() from None
