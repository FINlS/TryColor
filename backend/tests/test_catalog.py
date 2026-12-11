import json
import os
import sys
from uuid import uuid4

from alembic import command
from psycopg.errors import CheckViolation
from psycopg import sql
import pytest

from app import import_catalog
from app.color_science.conversion import DIGITAL_PROFILE, resolve_color
from app.color_science.difference import delta_e00
from app.core.config import DatabaseSettings
from app.core.database import connect_database, migration_config
from app.services import catalog


def payload(*, official=True, version="1"):
    # Reserved .invalid domain and expressly fictional fixtures, never bundled as official data.
    result = {
        "kind": "official" if official else "demo",
        "collection": {"slug": "test-collection", "name": "Test Collection"},
        "source": {
            "identifier": "test-only", "version": version, "retrieved_on": "2026-12-10",
            "description": "Software fixture only", "license": "Synthetic software test fixture only",
        },
        "colors": [{"code": "A", "name": "Test Color", "space": "hex", "value": "#aabbcc", "profile": DIGITAL_PROFILE}],
    }
    if official:
        result["manufacturer"] = {"slug": "test-manufacturer", "name": "TEST FIXTURE, not a manufacturer"}
        result["source"].update(
            uri="https://example.invalid/test-only", verified_by="Test fixture",
            verification_note="Synthetic data for exercising validation only.", artifact_sha256="f" * 64,
        )
    return result


@pytest.fixture
def db(monkeypatch):
    if os.getenv("TEST_POSTGRES_MIGRATIONS") != "1":
        pytest.skip("requires PostgreSQL with disposable database creation")
    dbname = f"colorreality_catalog_{uuid4().hex}"
    with connect_database(DatabaseSettings()) as admin:
        admin.autocommit = True
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
        try:
            monkeypatch.setenv("POSTGRES_DB", dbname)
            command.upgrade(migration_config(), "head")
            with connect_database(DatabaseSettings()) as connection:
                yield connection
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def test_csv_json_share_validation_and_digest(tmp_path):
    document = payload(official=False)
    document["colors"].append({
        "code": "B", "name": "Native", "space": "lab", "value": [50, 3, 5],
        "basis": "instrument", "conditions": {"illuminant": "D50", "observer": "10deg"},
    })
    as_json = tmp_path / "catalog.json"
    as_json.write_text(json.dumps(document), encoding="utf-8")
    as_csv = tmp_path / "catalog.csv"
    as_csv.write_text(
        f'code,name,space,value,profile,basis,illuminant,observer\n'
        f'B,Native,lab,"[50,3,5]",,instrument,D50,10deg\n'
        f'A,Test Color,hex,#AABBCC,{DIGITAL_PROFILE},,,\n', encoding="utf-8",
    )
    metadata = tmp_path / "metadata.json"
    del document["colors"]
    metadata.write_text(json.dumps(document), encoding="utf-8")
    first, second = catalog.load_catalog(as_json), catalog.load_catalog(as_csv, metadata_path=metadata)
    assert first.checksum == second.checksum
    assert first.rows == second.rows
    assert first.rows[1].exclusion_reason == "native_instrument_lab"


@pytest.mark.parametrize("change,expected", [
    (lambda data: data.pop("manufacturer"), "Official imports require"),
    (lambda data: data["source"].pop("license"), "source.license"),
    (lambda data: data["source"].pop("verification_note"), "Official imports require"),
    (lambda data: data["source"].update(uri="http://example.invalid"), "HTTPS URI"),
    (lambda data: data["source"].update(retrieved_on="2026-02-30"), "source.retrieved_on"),
    (lambda data: data["colors"].append(data["colors"][0]), "Duplicate color code"),
    (lambda data: data["colors"][0].update(space="lab", value=[50, False, 20]), "colors.0.value"),
    (lambda data: data["colors"][0].update(space="lab", value=[50, float("inf"), 20]), "finite numeric triplet"),
    (lambda data: data["colors"][0].update(space="xyz", value=[0.5, 2, 0.2]), "supported xyz range"),
    (lambda data: data["colors"][0].update(space="lab", value=[50, 2, 0], basis="instrument"), "cannot claim the digital"),
])
def test_catalog_rejects_invalid_input(change, expected):
    document = payload()
    change(document)
    with pytest.raises(catalog.CatalogImportError, match=expected):
        catalog.prepare_catalog(document)


def test_dry_run_never_opens_database_and_reports_exclusions(tmp_path, monkeypatch, capsys):
    source = tmp_path / "unprofiled.json"
    document = payload()
    del document["colors"][0]["profile"]
    source.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["import_catalog", str(source), "--dry-run"])

    def forbidden(_):
        pytest.fail("dry run opened a database connection")

    monkeypatch.setattr(import_catalog, "connect_database", forbidden)
    import_catalog.main()
    output = capsys.readouterr().out
    assert "matchable: 0" in output and "missing_profile: 1" in output and "no database writes" in output


def test_import_has_byte_row_and_csv_shape_limits(tmp_path, monkeypatch):
    source = tmp_path / "catalog.json"
    source.write_text('{"kind":"official","kind":"demo"}', encoding="utf-8")
    with pytest.raises(catalog.CatalogImportError, match="Duplicate JSON field"):
        catalog.load_catalog(source)
    with monkeypatch.context() as patches:
        patches.setattr(catalog, "MAX_IMPORT_BYTES", 2)
        with pytest.raises(catalog.CatalogImportError, match="2-byte limit"):
            catalog.load_catalog(source)
    with monkeypatch.context() as patches:
        patches.setattr(catalog, "MAX_IMPORT_ROWS", 0)
        with pytest.raises(catalog.CatalogImportError, match="colors"):
            catalog.prepare_catalog(payload())
    metadata = tmp_path / "metadata.json"
    metadata.write_text("{}", encoding="utf-8")
    source = tmp_path / "catalog.csv"
    source.write_text("code,name,space,value\nA,Short row,hex\n", encoding="utf-8")
    with pytest.raises(catalog.CatalogImportError, match="column count"):
        catalog.load_catalog(source, metadata_path=metadata)


def test_demo_seed_and_official_empty_default(db):
    lab = resolve_color("hex", "#526982").effective_lab
    assert catalog.search_catalog(db, lab) == ()
    result = catalog.match_catalogs(db, lab)
    assert result.official == () and len(result.demo) == 4
    closest = result.demo[0]
    assert closest.code == "DEMO-01" and closest.delta_e00 == pytest.approx(0)
    assert closest.kind == closest.provenance == "demo"
    assert closest.manufacturer_id is None and closest.manufacturer_name is None
    assert closest.profile == DIGITAL_PROFILE and closest.hex == "#526982"
    assert result.official_excluded == result.demo_excluded == 0


def test_database_ranking_exclusions_and_filters(db):
    query = (50.0, 0.0, 0.0)
    document = payload()
    document["colors"] = [
        {"code": code, "name": code, "space": "lab", "value": [lightness, 0, 0], "profile": DIGITAL_PROFILE}
        for code, lightness in [("T1", 50), ("T2", 50), ("Closer", 50.01001), ("Further", 50.01004)]
    ] + [
        {"code": "U", "name": "Unprofiled", "space": "hex", "value": "#777777"},
        {"code": "P", "name": "Incompatible", "space": "lab", "value": [50, 0, 0], "profile": "D50"},
        {"code": "N", "name": "Native", "space": "lab", "value": [50, 0, 0], "basis": "instrument",
         "conditions": {"illuminant": "D65", "observer": "10deg", "geometry": "45/0"}},
        {"code": "G", "name": "Out of gamut", "space": "lab", "value": [50, 200, 200], "profile": DIGITAL_PROFILE},
    ]
    publication = catalog.publish_catalog(db, catalog.prepare_catalog(document))
    assert publication.status == "published"
    result = catalog.match_catalogs(db, query, limit=50)
    assert result.official_excluded == 4 and result.demo_excluded == 0
    assert all(match.kind == "official" for match in result.official)
    assert all(match.kind == "demo" for match in result.demo)
    first, second, closer, further = result.official
    assert {first.code, second.code} == {"T1", "T2"} and first.color_id < second.color_id
    assert closer.code == "Closer" and further.code == "Further"
    assert round(closer.delta_e00, 3) == round(further.delta_e00, 3)
    assert all(match.delta_e00 == pytest.approx(delta_e00(query, match.lab)) for match in result.official)
    assert first.source_id == publication.source_id and first.artifact_checksum == "f" * 64
    assert first.source_uri == document["source"]["uri"] and first.verified_by == "Test fixture"
    assert first.manufacturer_name == document["manufacturer"]["name"]
    assert catalog.search_catalog(db, query, manufacturer_id=first.manufacturer_id, limit=1) == (first,)
    assert catalog.search_catalog(db, query, manufacturer_id=uuid4(), limit=1) == ()
    assert catalog.search_catalog(db, query, collection_id=first.collection_id) == result.official
    assert catalog.search_catalog(db, query, collection_id=first.collection_id, mode="demo") == ()
    with pytest.raises(ValueError, match="limit"):
        catalog.search_catalog(db, query, limit=51)
    with pytest.raises(ValueError, match="comparable"):
        catalog.search_catalog(db, (50, float("nan"), 0))
    native_id = db.execute("SELECT id FROM public.color_measurements WHERE name = 'Native'").fetchone()["id"]
    native = catalog.get_measurement(db, native_id)
    assert native.original_value == (50, 0, 0) and native.lab is None
    assert native.provenance == "measured_instrument" and native.conditions["observer"] == "10deg"


def test_exact_retry_conflict_and_archive_versions(db):
    query = (55, 0, 0)
    document = payload()
    prepared = catalog.prepare_catalog(document)
    first = catalog.publish_catalog(db, prepared)
    original = catalog.search_catalog(db, query)[0]
    assert catalog.publish_catalog(db, prepared) == catalog.ImportResult(first.source_id, None, "unchanged")
    document["colors"][0]["value"] = "#ABCDEF"
    with pytest.raises(catalog.CatalogImportError, match="different checksum"):
        catalog.publish_catalog(db, catalog.prepare_catalog(document))
    assert catalog.search_catalog(db, query) == (original,)
    document["source"]["version"] = "2"
    second = catalog.publish_catalog(db, catalog.prepare_catalog(document))
    assert second.archived_source_id == first.source_id
    current = catalog.search_catalog(db, query)[0]
    assert current.color_id == original.color_id and current.measurement_id != original.measurement_id
    assert current.hex == "#ABCDEF" and current.catalog_version == "2"
    assert catalog.get_measurement(db, original.measurement_id).archived_at is not None
    assert catalog.get_measurement(db, original.measurement_id).hex == "#AABBCC"
    assert catalog.publish_catalog(db, prepared).status == "unchanged_archived"
    assert catalog.search_catalog(db, query) == (current,)


def test_publish_rollback_keeps_previous_version_searchable(db):
    query = (55, 0, 0)
    first = catalog.publish_catalog(db, catalog.prepare_catalog(payload()))
    original = catalog.search_catalog(db, query)[0]
    db.execute("ALTER TABLE public.color_measurements ADD CHECK (name <> 'Rejected by fixture')")
    document = payload(version="2")
    document["colors"][0]["name"] = "Rejected by fixture"
    with pytest.raises(CheckViolation):
        catalog.publish_catalog(db, catalog.prepare_catalog(document))
    assert catalog.search_catalog(db, query) == (original,)
    assert db.execute("SELECT version FROM public.color_sources WHERE id = %s", (first.source_id,)).fetchone()["version"] == "1"
    assert db.execute("SELECT count(*) AS count FROM public.color_sources WHERE version = '2'").fetchone()["count"] == 0
