from pathlib import Path
import os

from app.core.config import DatabaseSettings
from app.core.database import connect_database
from app.repositories.media import collect


def main() -> None:
    root = os.getenv("BLOB_ROOT")
    if not root or not Path(root).is_dir():
        raise SystemExit("Set BLOB_ROOT to the existing private media directory.")
    with connect_database(DatabaseSettings()) as db:
        count = collect(db, Path(root))
    print(f"Removed {count} unreferenced media files.")


if __name__ == "__main__":
    main()
