from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from app.image_processing.smart_mask import DEFAULT_BACKEND, MODEL_BACKENDS, checked_weights, model_directory


def _install(directory: Path, backend: str):
    url, files = MODEL_BACKENDS[backend]
    destination = model_directory(directory, backend)
    destination.mkdir(parents=True, exist_ok=True)
    for name, (size, digest) in files.items():
        try:
            checked_weights(directory, name, backend=backend)
            continue
        except (FileNotFoundError, ValueError):
            pass
        temporary = None
        try:
            checksum, remaining = sha256(), size
            with urlopen(url + name, timeout=45) as response, NamedTemporaryFile(dir=destination, delete=False) as output:
                temporary = Path(output.name)
                while remaining >= 0 and (chunk := response.read(min(remaining + 1, 1024**2))):
                    remaining -= len(chunk)
                    checksum.update(chunk)
                    output.write(chunk)
            if remaining != 0 or checksum.hexdigest() != digest:
                raise SystemExit(f"Could not verify {name}.")
            temporary.replace(destination / name)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def main():
    parser = ArgumentParser(description="Install a pinned ONNX model for local segmentation.")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--backend", choices=MODEL_BACKENDS, default=DEFAULT_BACKEND,
                        help="default: slimsam; sam-vit-b uses more CPU and disk space")
    args = parser.parse_args()
    _install(args.directory, args.backend)
    print(f"Verified {args.backend} model files are ready.")


if __name__ == "__main__":
    main()
