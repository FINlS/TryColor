from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def candidates(db, *, modes, manufacturer_id, collection_id):
    filters = [
        "co.kind = ANY(%s)", "s.archived_at IS NULL",
        "((co.kind = 'official' AND s.verified_by IS NOT NULL AND cm.provenance <> 'demo')"
        " OR (co.kind = 'demo' AND cm.provenance = 'demo'))",
    ]
    params = [list(modes)]
    if manufacturer_id is not None:
        filters.append("co.manufacturer_id = %s")
        params.append(manufacturer_id)
    if collection_id is not None:
        filters.append("co.id = %s")
        params.append(collection_id)
    with db.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """SELECT cm.id, cm.paint_color_id, cm.lab, cm.exclusion_reason, co.kind
               FROM public.color_measurements cm
               JOIN public.color_sources s ON s.id = cm.source_id
               JOIN public.collections co ON co.id = s.collection_id
               WHERE """ + " AND ".join(filters), params,
        ).fetchall()


def measurements(db, ids):
    with db.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """SELECT cm.id AS measurement_id, cm.paint_color_id AS color_id, pc.code, cm.name,
                      co.kind, co.id AS collection_id, co.name AS catalog_name, s.version AS catalog_version,
                      co.manufacturer_id, mf.name AS manufacturer_name, cm.profile, cm.provenance,
                      cm.srgb, cm.xyz, cm.lab, cm.space, cm.original_value, cm.conditions, cm.exclusion_reason,
                      s.id AS source_id, s.identifier AS source_identifier, s.uri AS source_uri,
                      s.description AS source_description, s.license AS source_license, s.retrieved_on,
                      encode(s.content_sha256, 'hex') AS source_checksum,
                      encode(s.artifact_sha256, 'hex') AS artifact_checksum,
                      s.verified_by, s.verification_note, s.archived_at
               FROM public.color_measurements cm
               JOIN public.paint_colors pc ON pc.id = cm.paint_color_id
               JOIN public.color_sources s ON s.id = cm.source_id
               JOIN public.collections co ON co.id = s.collection_id
               LEFT JOIN public.manufacturers mf ON mf.id = co.manufacturer_id
               WHERE cm.id = ANY(%s)""", (ids,),
        ).fetchall()


def resolve_collection(cur, document):
    manufacturer_id = None
    if (manufacturer := document.manufacturer) is not None:
        cur.execute(
            """INSERT INTO public.manufacturers (slug, name, country, website, logo_uri, description)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (slug) DO NOTHING""",
            (manufacturer.slug, manufacturer.name, manufacturer.country, manufacturer.website,
             manufacturer.logo_uri, manufacturer.description),
        )
        stored = cur.execute(
            "SELECT id, name, country, website, logo_uri, description FROM public.manufacturers WHERE slug = %s",
            (manufacturer.slug,),
        ).fetchone()
        if any(value is not None and stored[key] != value for key, value in manufacturer.model_dump(exclude={"slug"}).items()):
            return None
        manufacturer_id = stored["id"]

    collection = document.collection
    cur.execute(
        """INSERT INTO public.collections (manufacturer_id, kind, slug, name, description)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT (manufacturer_id, slug) DO NOTHING""",
        (manufacturer_id, document.kind, collection.slug, collection.name, collection.description),
    )
    stored = cur.execute(
        """SELECT id, name, description FROM public.collections
           WHERE manufacturer_id IS NOT DISTINCT FROM %s AND slug = %s FOR UPDATE""",
        (manufacturer_id, collection.slug),
    ).fetchone()
    if any(value is not None and stored[key] != value for key, value in collection.model_dump(exclude={"slug"}).items()):
        return None
    return stored["id"]


def existing_source(cur, collection_id, source):
    return cur.execute(
        """SELECT id, content_sha256, archived_at FROM public.color_sources
           WHERE collection_id = %s AND identifier = %s AND version = %s""",
        (collection_id, source.identifier, source.version),
    ).fetchone()


def publish(cur, collection_id, source, checksum, rows):
    archived = cur.execute(
        """UPDATE public.color_sources SET archived_at = clock_timestamp()
           WHERE collection_id = %s AND archived_at IS NULL RETURNING id""", (collection_id,),
    ).fetchone()
    source_id = cur.execute(
        """INSERT INTO public.color_sources
               (collection_id, identifier, version, content_sha256, artifact_sha256, uri,
                description, license, retrieved_on, verified_by, verification_note)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (collection_id, source.identifier, source.version, checksum,
         bytes.fromhex(source.artifact_sha256) if source.artifact_sha256 else None, source.uri,
         source.description, source.license, source.retrieved_on, source.verified_by, source.verification_note),
    ).fetchone()["id"]
    codes = [row.code for row in rows]
    cur.execute(
        """INSERT INTO public.paint_colors (collection_id, code)
           SELECT %s, unnest(%s::text[]) ON CONFLICT (collection_id, code) DO NOTHING""",
        (collection_id, codes),
    )
    color_ids = {row["code"]: row["id"] for row in cur.execute(
        "SELECT id, code FROM public.paint_colors WHERE collection_id = %s AND code = ANY(%s)",
        (collection_id, codes),
    )}
    with cur.copy("""
        COPY public.color_measurements (collection_id, source_id, paint_color_id, name, space,
            original_value, profile, provenance, conditions, srgb, xyz, lab, exclusion_reason) FROM STDIN
    """) as copy:
        for row in rows:
            color = row.digital_color
            copy.write_row((
                collection_id, source_id, color_ids[row.code], row.name, row.space,
                Jsonb(row.value), row.profile, row.provenance, Jsonb(row.conditions.model_dump(exclude_none=True)),
                list(color.srgb) if color else None, list(color.xyz) if color else None,
                list(color.effective_lab) if color else None, row.exclusion_reason,
            ))
    return source_id, archived["id"] if archived else None
