"""Store private project images, immutable masks and renders."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004_project_media"
down_revision = "0003_telegram_accounts"
branch_labels = None
depends_on = None


def _id():
    return sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _created():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _ref(name, table, *, cascade=True):
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(f"public.{table}.id", ondelete="CASCADE" if cascade else None), nullable=False)


def upgrade():
    op.create_table(
        "storage_objects", _id(), _created(),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("public.users.id", ondelete="SET NULL")),
        sa.Column("mime", sa.String(32), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("size BETWEEN 1 AND 20971520", name="ck_storage_size"),
        sa.CheckConstraint("octet_length(sha256) = 32", name="ck_storage_hash"),
        schema="public",
    )
    op.create_index("ix_storage_owner", "storage_objects", ["owner_id"], schema="public")
    op.create_table(
        "project_images", _id(), _created(), _ref("project_id", "projects"),
        _ref("original_id", "storage_objects", cascade=False),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("project_id", "telegram_message_id", name="uq_project_image_message"),
        sa.UniqueConstraint("original_id", name="uq_project_image_original"), schema="public",
    )
    op.create_table(
        "image_revisions", _id(), _created(), _ref("image_id", "project_images"),
        _ref("raster_id", "storage_objects", cascade=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("width", sa.SmallInteger(), nullable=False), sa.Column("height", sa.SmallInteger(), nullable=False),
        sa.Column("warnings", JSONB(), nullable=False),
        sa.CheckConstraint("version > 0 AND width BETWEEN 1 AND 2048 AND height BETWEEN 1 AND 2048", name="ck_image_revision_dimensions"),
        sa.UniqueConstraint("image_id", "version", name="uq_image_revision_version"),
        sa.UniqueConstraint("raster_id", name="uq_image_revision_raster"), schema="public",
    )
    op.create_table(
        "surfaces", _id(), _created(), _ref("revision_id", "image_revisions"), schema="public",
    )
    op.create_index("ix_surface_revision", "surfaces", ["revision_id"], schema="public")
    op.create_table(
        "surface_masks", _id(), _created(), _ref("surface_id", "surfaces"),
        _ref("raster_id", "storage_objects", cascade=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("version > 0", name="ck_surface_mask_version"),
        sa.UniqueConstraint("surface_id", "version", name="uq_surface_mask_version"),
        sa.UniqueConstraint("raster_id", name="uq_surface_mask_raster"), schema="public",
    )
    op.create_table(
        "visualization_results", _id(), _created(), _ref("mask_id", "surface_masks"),
        _ref("raster_id", "storage_objects", cascade=False),
        sa.Column("algorithm", sa.String(40), nullable=False),
        sa.Column("target", JSONB(), nullable=False),
        sa.Column("warnings", JSONB(), nullable=False),
        sa.Column("target_key", sa.String(64), nullable=False),
        sa.UniqueConstraint("mask_id", "algorithm", "target_key", name="uq_visualization_input"),
        sa.UniqueConstraint("raster_id", name="uq_visualization_raster"), schema="public",
    )


def downgrade():
    # Rolling back the schema must not silently discard user media.
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM public.storage_objects) THEN RAISE EXCEPTION 'Project media exists; refusing to downgrade'; END IF; END $$")
    for table in ("visualization_results", "surface_masks", "surfaces", "image_revisions", "project_images", "storage_objects"):
        op.drop_table(table, schema="public")
