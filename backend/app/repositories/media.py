from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
from uuid import UUID, uuid4

from psycopg import Connection

_LOCK = 32902048
_QUOTA = 200 * 1024 * 1024
_MAX_FILE = 20 * 1024 * 1024
_REFERENCED = """
    SELECT original_id FROM public.project_images UNION ALL
    SELECT raster_id FROM public.image_revisions UNION ALL
    SELECT raster_id FROM public.surface_masks UNION ALL
    SELECT raster_id FROM public.visualization_results
"""


class MediaError(ValueError):
    pass


class ResourceNotFound(MediaError):
    pass


@dataclass(frozen=True, slots=True)
class Asset:
    data: bytes
    mime: str


class MediaStore:
    def __init__(self, db: Connection, root: Path, owner: UUID):
        self.db, self.root, self.owner = db, root, owner
        self._staged = 0
        self.db.execute("SELECT pg_advisory_xact_lock_shared(%s)", (_LOCK,))

    def begin_write(self) -> None:
        self.db.execute("SELECT id FROM public.users WHERE id = %s FOR UPDATE", (self.owner,))

    def write(self, data: bytes, mime: str) -> UUID:
        if not 0 < len(data) <= _MAX_FILE:
            raise MediaError("Output exceeds the file size limit.")
        size = self.db.execute(
            f"SELECT coalesce(sum(size), 0) AS used FROM public.storage_objects WHERE owner_id = %s AND id IN ({_REFERENCED})",
            (self.owner,),
        ).fetchone()["used"]
        # Include the assets already staged by this transaction but not linked yet.
        if size + self._staged + len(data) > _QUOTA:
            raise MediaError("Project storage quota reached. Delete some media before trying again.")
        key = uuid4()
        self.db.execute(
            "INSERT INTO public.storage_objects (id, owner_id, mime, size, sha256) VALUES (%s, %s, %s, %s, %s)",
            (key, self.owner, mime, len(data), sha256(data).digest()),
        )
        part = self.root / f"{key}.part"
        with part.open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(part, self.root / f"{key}.blob")
        self._staged += len(data)
        return key

    def read(self, key: UUID) -> Asset:
        row = self.db.execute(
            "SELECT mime, size, sha256 FROM public.storage_objects WHERE id = %s AND owner_id = %s", (key, self.owner),
        ).fetchone()
        if row is None:
            raise MediaError("File is not available.")
        with (self.root / f"{key}.blob").open("rb") as source:
            data = source.read(row["size"] + 1)
        if len(data) != row["size"] or sha256(data).digest() != row["sha256"]:
            raise MediaError("Stored file could not be verified.")
        return Asset(data, row["mime"])


def collect(db: Connection, root: Path) -> int:
    """An exclusive lock prevents removal while a transaction reads or publishes assets."""
    db.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
    db.execute(f"DELETE FROM public.storage_objects WHERE id NOT IN ({_REFERENCED})")
    count = 0
    for path in root.iterdir():
        if path.suffix not in {".part", ".blob"} or not path.is_file():
            continue
        try:
            key = UUID(path.stem)
        except ValueError:
            continue
        if str(key) != path.stem:
            continue
        if path.suffix == ".part" or db.execute("SELECT 1 FROM public.storage_objects WHERE id = %s", (key,)).fetchone() is None:
            path.unlink(missing_ok=True)
            count += 1
    return count


def revision(db: Connection, owner: UUID, revision_id: UUID, *, protect: bool = False):
    lock = " FOR SHARE OF p, i, r" if protect else ""
    return db.execute(
        """SELECT r.*, i.original_id, i.project_id FROM public.image_revisions r
           JOIN public.project_images i ON r.image_id = i.id JOIN public.projects p ON i.project_id = p.id
           WHERE r.id = %s AND p.user_id = %s""" + lock, (revision_id, owner),
    ).fetchone()


def mask(db: Connection, owner: UUID, surface_id: UUID, version: int | None = None):
    return db.execute(
        """SELECT m.*, r.id AS revision_id, r.raster_id AS revision_raster FROM public.surface_masks m
           JOIN public.surfaces s ON m.surface_id = s.id JOIN public.image_revisions r ON s.revision_id = r.id
           JOIN public.project_images i ON r.image_id = i.id JOIN public.projects p ON i.project_id = p.id
           WHERE s.id = %s AND p.user_id = %s AND (%s::integer IS NULL OR m.version = %s)
           ORDER BY m.version DESC LIMIT 1""", (surface_id, owner, version, version),
    ).fetchone()


def variant(db: Connection, owner: UUID, variant_id: UUID):
    return db.execute(
        """SELECT v.*, r.id AS revision_id, r.raster_id AS revision_raster FROM public.visualization_results v
           JOIN public.surface_masks m ON v.mask_id = m.id JOIN public.surfaces s ON m.surface_id = s.id
           JOIN public.image_revisions r ON s.revision_id = r.id JOIN public.project_images i ON r.image_id = i.id
           JOIN public.projects p ON i.project_id = p.id WHERE v.id = %s AND p.user_id = %s""",
        (variant_id, owner),
    ).fetchone()
