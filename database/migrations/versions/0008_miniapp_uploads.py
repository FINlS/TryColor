"""Support idempotent photo uploads from both Telegram interfaces."""

from alembic import op
import sqlalchemy as sa

revision = "0008_miniapp_uploads"
down_revision = "0007_image_white_balance"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("project_images", sa.Column("miniapp_upload_id", sa.Uuid()), schema="public")
    op.alter_column("project_images", "telegram_message_id", nullable=True, schema="public")
    op.create_unique_constraint("uq_project_image_miniapp_upload", "project_images", ["project_id", "miniapp_upload_id"], schema="public")
    op.create_check_constraint(
        "ck_project_image_upload_source", "project_images",
        "(telegram_message_id IS NOT NULL) <> (miniapp_upload_id IS NOT NULL)", schema="public",
    )


def downgrade():
    # Refuse to roll back while there are uploads that the older schema cannot represent.
    op.alter_column("project_images", "telegram_message_id", nullable=False, schema="public")
    op.drop_constraint("ck_project_image_upload_source", "project_images", schema="public")
    op.drop_constraint("uq_project_image_miniapp_upload", "project_images", schema="public")
    op.drop_column("project_images", "miniapp_upload_id", schema="public")
