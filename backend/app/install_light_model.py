"""Explicit, preflight-gated installer. The bot never calls this module."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from shutil import disk_usage
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from app.image_processing.light_model import (
    LICENSE_URL,
    MODEL_URL,
    check_runtime,
    matches_model_file,
    model_files,
    model_inventory,
    verify_install,
)
from app.image_processing.raster import ImageProcessingError


def _install(directory: Path, device: str) -> None:
    check_runtime(device)
    files = model_files(device)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        inventory = model_inventory(directory, files, incomplete=True)
        needed = {
            name: spec for name, spec in files.items()
            if name not in inventory or not matches_model_file(directory / name, spec, inventory[name])
        }
        if disk_usage(directory).free < sum(size for size, _ in needed.values()):
            raise ImageProcessingError("lighting_unavailable", "Not enough free disk space to install local lighting.")
        for name, (size, digest) in needed.items():
            destination = directory / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            url = LICENSE_URL if name == "LICENSE-MODEL" else MODEL_URL + name
            temporary = None
            try:
                checksum, remaining = sha256(), size
                with urlopen(url, timeout=60) as response, NamedTemporaryFile(
                    dir=destination.parent, delete=False,
                ) as output:
                    temporary = Path(output.name)
                    while remaining >= 0 and (chunk := response.read(min(remaining + 1, 1024**2))):
                        remaining -= len(chunk)
                        checksum.update(chunk)
                        output.write(chunk)
                if remaining != 0 or checksum.hexdigest() != digest:
                    raise ImageProcessingError("lighting_unavailable", f"Could not verify official model asset {name}.")
                temporary.replace(destination)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        model_inventory(directory, files)
    except ImageProcessingError:
        raise
    except Exception:
        raise ImageProcessingError("lighting_unavailable", "Could not install the local lighting model.") from None


def main() -> None:
    parser = ArgumentParser(description="Check or explicitly install the pinned local Marigold lighting model.")
    parser.add_argument("directory", type=Path, nargs="?", help="dedicated model directory, not shared between variants")
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda", help="CUDA/FP16 (default) or CPU/FP32")
    parser.add_argument("--check", action="store_true", help="check local runtime and device; verify files if given")
    parser.add_argument("--accept-license", action="store_true", help=f"accept the CreativeML Open RAIL++-M terms: {LICENSE_URL}")
    args = parser.parse_args()
    try:
        if args.check:
            check_runtime(args.device)
            if args.directory is not None:
                verify_install(args.directory, args.device)
            print("Local lighting preflight passed; benchmark real inference before enabling it.")
            return
        if args.directory is None or not args.accept_license:
            parser.error("installation requires a directory and --accept-license")
        _install(args.directory, args.device)
    except ImageProcessingError as error:
        parser.exit(1, f"{error}\n")
    print("Verified local lighting files are ready for offline benchmarking. The bot was not enabled.")


if __name__ == "__main__":
    main()
