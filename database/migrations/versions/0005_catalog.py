"""Versioned digital paint catalog and explicitly synthetic DEMO swatches."""

from alembic import op

revision = "0005_catalog"
down_revision = "0004_project_media"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.manufacturers (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            slug varchar(80) NOT NULL UNIQUE,
            name varchar(160) NOT NULL,
            country varchar(2),
            website varchar(1024),
            logo_uri varchar(1024),
            description varchar(1000),
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE public.collections (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            manufacturer_id uuid REFERENCES public.manufacturers(id),
            kind varchar(8) NOT NULL,
            slug varchar(80) NOT NULL,
            name varchar(160) NOT NULL,
            description varchar(1000),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE NULLS NOT DISTINCT (manufacturer_id, slug),
            CHECK ((kind = 'official' AND manufacturer_id IS NOT NULL)
                OR (kind = 'demo' AND manufacturer_id IS NULL))
        )
    """)
    op.execute("""
        CREATE TABLE public.color_sources (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            collection_id uuid NOT NULL REFERENCES public.collections(id),
            identifier varchar(80) NOT NULL,
            version varchar(80) NOT NULL,
            content_sha256 bytea NOT NULL CHECK (octet_length(content_sha256) = 32),
            artifact_sha256 bytea CHECK (octet_length(artifact_sha256) = 32),
            uri varchar(1024),
            description varchar(1000) NOT NULL,
            license varchar(1000) NOT NULL,
            retrieved_on date NOT NULL,
            verified_by varchar(160),
            verification_note varchar(1000),
            created_at timestamptz NOT NULL DEFAULT now(),
            archived_at timestamptz,
            UNIQUE (collection_id, identifier, version),
            UNIQUE (id, collection_id),
            CHECK ((verified_by IS NULL AND verification_note IS NULL)
                OR (verified_by IS NOT NULL AND verification_note IS NOT NULL AND uri IS NOT NULL))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_color_sources_active_collection ON public.color_sources (collection_id)
        WHERE archived_at IS NULL
    """)
    op.execute("""
        CREATE TABLE public.paint_colors (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            collection_id uuid NOT NULL REFERENCES public.collections(id),
            code varchar(80) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (collection_id, code),
            UNIQUE (id, collection_id)
        )
    """)
    op.execute("""
        CREATE TABLE public.color_measurements (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            collection_id uuid NOT NULL,
            source_id uuid NOT NULL,
            paint_color_id uuid NOT NULL,
            name varchar(160) NOT NULL,
            space varchar(4) NOT NULL CHECK (space IN ('hex', 'srgb', 'xyz', 'lab')),
            original_value jsonb NOT NULL,
            profile varchar(80),
            provenance varchar(24) NOT NULL CHECK (provenance IN ('manufacturer_official', 'measured_instrument', 'demo')),
            conditions jsonb NOT NULL,
            srgb double precision[],
            xyz double precision[],
            lab double precision[],
            exclusion_reason varchar(40),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (source_id, paint_color_id),
            FOREIGN KEY (source_id, collection_id) REFERENCES public.color_sources(id, collection_id),
            FOREIGN KEY (paint_color_id, collection_id) REFERENCES public.paint_colors(id, collection_id),
            CHECK (CASE WHEN space = 'hex' THEN jsonb_typeof(original_value) = 'string'
                        ELSE jsonb_typeof(original_value) = 'array' END),
            CHECK ((exclusion_reason IS NOT NULL AND srgb IS NULL AND xyz IS NULL AND lab IS NULL)
                OR (exclusion_reason IS NULL AND profile IS NOT DISTINCT FROM 'digital_srgb_d65_2'
                    AND provenance <> 'measured_instrument' AND srgb IS NOT NULL AND xyz IS NOT NULL AND lab IS NOT NULL
                    AND cardinality(srgb) = 3 AND cardinality(xyz) = 3 AND cardinality(lab) = 3
                    AND array_position(srgb, NULL) IS NULL AND array_position(xyz, NULL) IS NULL
                    AND array_position(lab, NULL) IS NULL
                    AND 0 <= ALL (srgb) AND 1 >= ALL (srgb)
                    AND '-Infinity'::float8 < ALL (xyz) AND 'Infinity'::float8 > ALL (xyz)
                    AND lab[1] BETWEEN 0 AND 100 AND lab[2] BETWEEN -200 AND 200 AND lab[3] BETWEEN -200 AND 200))
        )
    """)
    op.create_index("ix_color_measurements_paint_color", "color_measurements", ["paint_color_id"], schema="public")
    # Frozen sRGB/D65 derivative values for four invented HEX swatches, not paint references.
    op.execute("""
        WITH demo AS (
            INSERT INTO public.collections (kind, slug, name, description)
            VALUES ('demo', 'synthetic-swatches', 'DEMO: Synthetic Swatches', 'Invented digital colors; no manufacturer.')
            RETURNING id
        ), source AS (
            INSERT INTO public.color_sources (collection_id, identifier, version, content_sha256, description, license, retrieved_on)
            SELECT id, 'colorreality-demo', '1', sha256(convert_to('#526982,#D6BF96,#8FA58B,#A76551', 'UTF8')),
                   'Synthetic swatches bundled with ColorReality. Not manufacturer or measured data.',
                   'Synthetic demonstration only; not a commercial paint catalog.', DATE '2026-12-10'
            FROM demo RETURNING id, collection_id
        ), swatches (code, name, hex, srgb, xyz, lab) AS (VALUES
            ('DEMO-01', 'Synthetic Blue', '#526982', ARRAY[0.3215686274509804,0.4117647058823529,0.5098039215686274],
             ARRAY[0.12559787168918027,0.13508409811707242,0.23065425884043853], ARRAY[43.51951702223803,-1.8743754463254048,-16.595860922135984]),
            ('DEMO-02', 'Synthetic Sand', '#D6BF96', ARRAY[0.8392156862745098,0.7490196078431373,0.5882352941176471],
             ARRAY[0.5186535797208006,0.5376051004913468,0.36499907743744947], ARRAY[78.32188020414145,2.027728394174866,23.700037427454834]),
            ('DEMO-03', 'Synthetic Green', '#8FA58B', ARRAY[0.5607843137254902,0.6470588235294118,0.5450980392156862],
             ARRAY[0.2944168837928106,0.3461368138805861,0.295569321081207], ARRAY[65.44678012615695,-12.754684827889662,10.93650286488339]),
            ('DEMO-04', 'Synthetic Clay', '#A76551', ARRAY[0.6549019607843137,0.396078431372549,0.3176470588235294],
             ARRAY[0.22074515696102887,0.18117968187595793,0.10119394471429405], ARRAY[49.638878704773546,24.4166183313293,22.583760660622552])
        ), colors AS (
            INSERT INTO public.paint_colors (id, collection_id, code)
            SELECT ('00000000-0000-4000-8000-00000000000' || right(code, 1))::uuid, demo.id, code
            FROM demo CROSS JOIN swatches RETURNING id, code
        )
        INSERT INTO public.color_measurements
            (collection_id, source_id, paint_color_id, name, space, original_value, profile, provenance, conditions, srgb, xyz, lab)
        SELECT source.collection_id, source.id, colors.id, name, 'hex', to_jsonb(hex), 'digital_srgb_d65_2', 'demo',
               '{}'::jsonb, srgb, xyz, lab
        FROM source CROSS JOIN colors JOIN swatches USING (code)
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.color_sources s JOIN public.collections c ON c.id = s.collection_id
                       WHERE c.kind <> 'demo' OR c.slug <> 'synthetic-swatches' OR s.identifier <> 'colorreality-demo' OR s.version <> '1')
            THEN RAISE EXCEPTION 'Imported catalog versions exist; refusing to downgrade';
            END IF;
        END $$
    """)
    for table in ("color_measurements", "paint_colors", "color_sources", "collections", "manufacturers"):
        op.drop_table(table, schema="public")
