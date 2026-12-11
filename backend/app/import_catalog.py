from argparse import ArgumentParser, RawDescriptionHelpFormatter
from collections import Counter
from pathlib import Path

from psycopg import Error as DatabaseError
from pydantic import ValidationError

from app.core.config import DatabaseSettings
from app.core.database import connect_database
from app.services.catalog import CatalogImportError, load_catalog, publish_catalog


def main() -> None:
    parser = ArgumentParser(
        description="Validate or publish a ColorReality digital catalog. Without --publish, nothing is written.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="""JSON keys: kind (official/demo), collection {slug,name,description?},
source {identifier,version,description,license,retrieved_on (YYYY-MM-DD),uri?,
        verified_by?,verification_note?,artifact_sha256?},
manufacturer? {slug,name,country?,website?,logo_uri?,description?},
colors [{code,name,space,value,profile?,basis?,conditions?}].
CSV: code,name,space,value[,profile,basis,illuminant,observer,geometry,instrument,measured_on].
     Supply the same top-level JSON metadata without colors via --metadata.
value is #RRGGBB for hex or a JSON numeric array for srgb, xyz, or lab.
For digital matching, explicitly supply profile digital_srgb_d65_2.
Set basis=instrument only for native Lab; these rows are retained but not matched.
Official publication requires the original publisher's HTTPS URI, manufacturer,
license, and a named operator's verification of the source, rights, and profile.
The CLI validates metadata, but does not independently contact the publisher.
A newly published version replaces the active collection. The old version stays
addressable by measurement ID. Reimporting an exact archived version is a no-op.""",
    )
    parser.add_argument("file", type=Path)
    parser.add_argument("--metadata", type=Path, help="JSON metadata sidecar required for CSV")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--dry-run", action="store_true", help="Validate offline (default); no DB conflict check")
    actions.add_argument("--publish", action="store_true", help="Publish the validated version in PostgreSQL")
    args = parser.parse_args()
    try:
        prepared = load_catalog(args.file, metadata_path=args.metadata)
    except (CatalogImportError, OSError) as exc:
        parser.exit(1, f"Catalog validation failed: {exc}\n")
    document = prepared.document
    excluded = Counter(row.exclusion_reason for row in prepared.rows if row.exclusion_reason)
    print(f"Validated {document.kind.upper()} catalog {document.source.identifier} / {document.source.version}")
    print(f"Rows: {len(prepared.rows)} | matchable: {len(prepared.rows) - excluded.total()} | excluded: {excluded.total()}")
    for reason, count in sorted(excluded.items()):
        print(f"  {reason}: {count}")
    print(f"Normalized content SHA-256: {prepared.checksum.hex()}")
    if not args.publish:
        print("Dry run: no database writes or conflict checks.")
        return
    try:
        with connect_database(DatabaseSettings()) as db:
            result = publish_catalog(db, prepared)
    except CatalogImportError as exc:
        parser.exit(1, f"Catalog was not published: {exc}\n")
    except (DatabaseError, ValidationError):
        parser.exit(1, "Catalog was not published: check database settings and apply migrations.\n")
    print(f"{result.status}: source {result.source_id}")
    if result.archived_source_id:
        print(f"Archived source {result.archived_source_id}")


if __name__ == "__main__":
    main()
