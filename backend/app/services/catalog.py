import csv
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from heapq import nsmallest
from io import StringIO
import json
from math import isfinite
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import numpy as np
from psycopg import Connection
from psycopg.rows import dict_row
from pydantic import AfterValidator, BaseModel, ConfigDict, StrictFloat, StringConstraints, ValidationError, field_validator, model_validator

from app.color_science.conversion import DIGITAL_PROFILE, ColorSpace, DigitalColor, Triplet, hex_to_srgb, resolve_color, srgb_to_hex
from app.color_science.difference import delta_e00
from app.repositories import catalog as repo

CatalogKind = Literal["official", "demo"]
MAX_IMPORT_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 32 * 1024
MAX_IMPORT_ROWS = 50_000
_CSV_REQUIRED = {"code", "name", "space", "value"}
_CONDITIONS = ("illuminant", "observer", "geometry", "instrument", "measured_on")
_CSV_OPTIONAL = {"profile", "basis", *_CONDITIONS}


class CatalogImportError(ValueError):
    pass


def _plain(value: str) -> str:
    if any(ord(c) < 32 or 127 <= ord(c) < 160 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError("Text must not contain control characters or invalid Unicode")
    return value


def _https(value: str) -> str:
    parts = urlsplit(value)
    if any(c.isspace() for c in value) or parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("Expected an HTTPS URI without credentials")
    _ = parts.port  # validates an explicitly supplied port
    return value


Slug = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80), AfterValidator(_plain)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160), AfterValidator(_plain)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000), AfterValidator(_plain)]
HttpsUri = Annotated[str, StringConstraints(min_length=1, max_length=1024), AfterValidator(_plain), AfterValidator(_https)]
IsoDate = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(lambda value: date.fromisoformat(value).isoformat())]


class ImportModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Collection(ImportModel):
    slug: Slug
    name: Name
    description: Description | None = None


class Manufacturer(Collection):
    country: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")] | None = None
    website: HttpsUri | None = None
    logo_uri: HttpsUri | None = None


class Source(ImportModel):
    identifier: Slug
    version: Short
    uri: HttpsUri | None = None
    description: Description
    license: Description
    retrieved_on: IsoDate
    artifact_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    verified_by: Name | None = None
    verification_note: Description | None = None


class Conditions(ImportModel):
    illuminant: Short | None = None
    observer: Short | None = None
    geometry: Short | None = None
    instrument: Name | None = None
    measured_on: IsoDate | None = None


class ColorRow(ImportModel):
    code: Short
    name: Name
    space: Literal["hex", "srgb", "xyz", "lab"]
    value: str | tuple[StrictFloat, StrictFloat, StrictFloat]
    profile: Short | None = None
    basis: Literal["digital", "instrument"] = "digital"
    conditions: Conditions = Conditions()

    @field_validator("value")
    @classmethod
    def normalize_hex(cls, value):
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_coordinates(self):
        if self.basis == "instrument" and self.space != "lab":
            raise ValueError("Instrument values must be native Lab, not digital encodings")
        if self.basis == "instrument" and self.profile == DIGITAL_PROFILE:
            raise ValueError("Instrument Lab cannot claim the digital sRGB profile")
        if self.space == "hex":
            hex_to_srgb(self.value)
            return self
        if not isinstance(self.value, tuple) or not all(map(isfinite, self.value)):
            raise ValueError("Expected a finite numeric triplet")
        bounds = {"srgb": ((0, 1),) * 3, "xyz": ((0, 2), (0, 1), (0, 2)), "lab": ((0, 100), (-200, 200), (-200, 200))}
        if not all(lo <= value <= hi for value, (lo, hi) in zip(self.value, bounds[self.space], strict=True)):
            raise ValueError(f"Components outside supported {self.space} range")
        return self


class CatalogDocument(ImportModel):
    kind: CatalogKind
    collection: Collection
    manufacturer: Manufacturer | None = None
    source: Source
    colors: tuple[ColorRow, ...]

    @field_validator("colors", mode="before")
    @classmethod
    def row_limit(cls, value):
        if not isinstance(value, list) or not 1 <= len(value) <= MAX_IMPORT_ROWS:
            raise ValueError(f"Expected 1 to {MAX_IMPORT_ROWS} colors")
        return value

    @model_validator(mode="after")
    def validate_publication(self):
        if self.kind == "official":
            if not (self.manufacturer and self.source.uri and self.source.verified_by and self.source.verification_note):
                raise ValueError("Official imports require manufacturer, source URI, verifier, and verification note")
        elif self.manufacturer or self.source.verified_by or self.source.verification_note:
            raise ValueError("DEMO imports must not claim a manufacturer or official verification")
        elif self.collection.slug == "synthetic-swatches":
            raise ValueError("The bundled synthetic-swatches collection is reserved")
        seen = set()
        for index, row in enumerate(self.colors, start=1):
            if row.code in seen:
                raise ValueError(f"Duplicate color code at data row {index}")
            seen.add(row.code)
        return self


@dataclass(frozen=True, slots=True)
class ImportRow:
    code: str
    name: str
    space: ColorSpace
    value: str | Triplet
    profile: str | None
    provenance: str
    conditions: Conditions
    digital_color: DigitalColor | None
    exclusion_reason: str | None


@dataclass(frozen=True, slots=True)
class PreparedCatalog:
    document: CatalogDocument
    checksum: bytes
    rows: tuple[ImportRow, ...]


@dataclass(frozen=True, slots=True)
class ImportResult:
    source_id: UUID
    archived_source_id: UUID | None
    status: Literal["published", "unchanged", "unchanged_archived"]


def prepare_catalog(payload: object) -> PreparedCatalog:
    try:
        document = CatalogDocument.model_validate(payload)
    except ValidationError as exc:
        issues = exc.errors(include_input=False, include_url=False, include_context=False)
        report = [f"{'.'.join(map(str, issue['loc'])) or 'catalog'}: {issue['msg']}" for issue in issues[:20]]
        if len(issues) > 20:
            report.append(f"{len(issues) - 20} additional validation errors")
        raise CatalogImportError("\n".join(report)) from None

    rows = []
    document = document.model_copy(update={"colors": tuple(sorted(document.colors, key=lambda row: row.code))})
    for row in document.colors:
        digital = None
        if row.basis == "instrument":
            reason = "native_instrument_lab"
        elif row.profile != DIGITAL_PROFILE:
            reason = "missing_profile" if row.profile is None else "unsupported_profile"
        else:
            digital = resolve_color(row.space, row.value, profile=DIGITAL_PROFILE)
            reason = None if digital.in_srgb_gamut else "outside_srgb_gamut"
            if reason:
                digital = None
        provenance = (
            "demo" if document.kind == "demo" else
            "measured_instrument" if row.basis == "instrument" else "manufacturer_official"
        )
        rows.append(ImportRow(
            row.code, row.name, row.space, row.value, row.profile, provenance, row.conditions, digital, reason,
        ))
    canonical = json.dumps(document.model_dump(mode="json"), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return PreparedCatalog(document, sha256(canonical.encode("utf-8")).digest(), tuple(rows))


def _read(path: Path, limit: int) -> str:
    if not path.is_file():
        raise CatalogImportError("Expected a regular catalog file")
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise CatalogImportError(f"File exceeds the {limit}-byte limit")
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        raise CatalogImportError("Catalog files must be UTF-8") from None


def _object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CatalogImportError("Duplicate JSON field")
        result[key] = value
    return result


def _json(text: str, label: str):
    try:
        return json.loads(text, object_pairs_hook=_object_pairs)
    except (ValueError, RecursionError) as exc:
        raise CatalogImportError(f"{label}: {exc if isinstance(exc, CatalogImportError) else 'Invalid JSON'}") from None


def load_catalog(path: Path, *, metadata_path: Path | None = None) -> PreparedCatalog:
    suffix = path.suffix.lower()
    if suffix == ".json" and metadata_path is None:
        return prepare_catalog(_json(_read(path, MAX_IMPORT_BYTES), "Catalog"))
    if suffix != ".csv" or metadata_path is None:
        raise CatalogImportError("Use one JSON catalog or a CSV with a JSON metadata sidecar")
    metadata = _json(_read(metadata_path, MAX_METADATA_BYTES), "Metadata")
    if not isinstance(metadata, dict) or "colors" in metadata:
        raise CatalogImportError("CSV metadata must be an object without a colors field")
    reader = csv.DictReader(StringIO(_read(path, MAX_IMPORT_BYTES), newline=""), strict=True)
    colors = []
    try:
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not _CSV_REQUIRED <= set(headers) <= _CSV_REQUIRED | _CSV_OPTIONAL:
            raise CatalogImportError("CSV requires unique code,name,space,value headers and only supported optional fields")
        for raw in reader:
            if len(colors) >= MAX_IMPORT_ROWS:
                raise CatalogImportError(f"CSV exceeds the {MAX_IMPORT_ROWS}-row limit")
            if None in raw or any(value is None for value in raw.values()):
                raise CatalogImportError(f"CSV line {reader.line_num}: column count differs from header")
            row = {key: value for key, value in raw.items() if key in _CSV_REQUIRED or (key not in _CONDITIONS and value)}
            if row["space"] != "hex":
                row["value"] = _json(row["value"], f"CSV line {reader.line_num} value")
            row["conditions"] = {key: raw[key] for key in _CONDITIONS if raw.get(key)}
            colors.append(row)
    except csv.Error:
        raise CatalogImportError(f"Malformed CSV at line {reader.line_num}") from None
    return prepare_catalog({**metadata, "colors": colors})


def publish_catalog(db: Connection, prepared: PreparedCatalog) -> ImportResult:
    """Publish or leave an identical version untouched, even if it was archived."""
    document = prepared.document
    with db.transaction(), db.cursor(row_factory=dict_row) as cur:
        collection_id = repo.resolve_collection(cur, document)
        if collection_id is None:
            raise CatalogImportError("Manufacturer or collection slug already has different metadata")
        existing = repo.existing_source(cur, collection_id, document.source)
        if existing is not None:
            if existing["content_sha256"] != prepared.checksum:
                raise CatalogImportError("Source identifier and version exist with a different checksum; use a new version")
            return ImportResult(existing["id"], None, "unchanged_archived" if existing["archived_at"] else "unchanged")
        source_id, archived = repo.publish(cur, collection_id, document.source, prepared.checksum, prepared.rows)
        return ImportResult(source_id, archived, "published")


@dataclass(frozen=True, slots=True)
class CatalogMeasurement:
    measurement_id: UUID
    color_id: UUID
    code: str
    name: str
    kind: CatalogKind
    collection_id: UUID
    catalog_name: str
    catalog_version: str
    manufacturer_id: UUID | None
    manufacturer_name: str | None
    profile: str | None
    provenance: str
    srgb: Triplet | None
    xyz: Triplet | None
    lab: Triplet | None
    space: ColorSpace
    original_value: str | Triplet
    conditions: dict[str, str]
    exclusion_reason: str | None
    source_id: UUID
    source_identifier: str
    source_uri: str | None
    source_description: str
    source_license: str
    retrieved_on: date
    source_checksum: str
    artifact_checksum: str | None
    verified_by: str | None
    verification_note: str | None
    archived_at: datetime | None

    @property
    def hex(self) -> str | None:
        return srgb_to_hex(self.srgb) if self.srgb is not None else None


@dataclass(frozen=True, slots=True)
class CatalogMatch(CatalogMeasurement):
    delta_e00: float


@dataclass(frozen=True, slots=True)
class CatalogMatches:
    official: tuple[CatalogMatch, ...]
    demo: tuple[CatalogMatch, ...]
    official_excluded: int = 0
    demo_excluded: int = 0


def _measurement_values(row):
    return {key: tuple(value) if isinstance(value, list) else value for key, value in row.items()}


def get_measurement(db: Connection, measurement_id: UUID) -> CatalogMeasurement | None:
    """Retrieve the exact reference, even after another version replaces it."""
    rows = repo.measurements(db, [measurement_id])
    return CatalogMeasurement(**_measurement_values(rows[0])) if rows else None


def _rank(db, lab, *, modes, limit, manufacturer_id, collection_id):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Catalog limit must be an integer from 1 to 50")
    query = np.asarray(lab)
    if (query.shape != (3,) or query.dtype.kind not in "iuf" or not np.isfinite(query).all()
            or any(isinstance(component, (bool, np.bool_)) for component in lab)
            or not 0 <= query[0] <= 100 or not np.all(np.abs(query[1:].astype(float)) <= 200)):
        raise ValueError("Expected comparable digital Lab: L 0..100, a/b -200..200")
    groups = {mode: [] for mode in modes}
    excluded = dict.fromkeys(modes, 0)
    for row in repo.candidates(db, modes=modes, manufacturer_id=manufacturer_id, collection_id=collection_id):
        if row["lab"] is None:
            excluded[row["kind"]] += 1
        else:
            groups[row["kind"]].append(row)
    ranked = {}
    for mode, candidates in groups.items():
        distances = delta_e00(query, [row["lab"] for row in candidates]) if candidates else ()
        ranked[mode] = nsmallest(
            limit, zip(distances, candidates, strict=True), key=lambda pair: (pair[0], pair[1]["paint_color_id"]),
        )
    ids = [row["id"] for matches in ranked.values() for _, row in matches]
    details = {row["measurement_id"]: row for row in repo.measurements(db, ids)} if ids else {}
    return {
        mode: tuple(CatalogMatch(**_measurement_values(details[row["id"]]), delta_e00=float(distance)) for distance, row in matches)
        for mode, matches in ranked.items()
    }, excluded


def search_catalog(
    db: Connection, lab: Triplet, *, mode: CatalogKind = "official", limit: int = 5,
    manufacturer_id: UUID | None = None, collection_id: UUID | None = None,
) -> tuple[CatalogMatch, ...]:
    if mode not in ("official", "demo"):
        raise ValueError("Catalog mode must be official or demo")
    ranked, _ = _rank(db, lab, modes=(mode,), limit=limit, manufacturer_id=manufacturer_id, collection_id=collection_id)
    return ranked[mode]


def match_catalogs(
    db: Connection, lab: Triplet, *, limit: int = 5,
    manufacturer_id: UUID | None = None, collection_id: UUID | None = None,
) -> CatalogMatches:
    """Rank the two catalogs side by side, without ever mixing the two lists."""
    ranked, excluded = _rank(
        db, lab, modes=("official", "demo"), limit=limit, manufacturer_id=manufacturer_id, collection_id=collection_id,
    )
    return CatalogMatches(ranked["official"], ranked["demo"], excluded["official"], excluded["demo"])
