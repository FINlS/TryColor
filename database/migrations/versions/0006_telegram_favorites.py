"""Store private color bookmarks and opt-in for Telegram uploads."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_telegram_favorites"
down_revision = "0005_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_settings", sa.Column("telegram_media_consent", sa.Boolean(), nullable=False, server_default=sa.false()), schema="public")
    op.create_table(
        "telegram_color_favorites",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("public.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sample_key", sa.String(64), nullable=False),
        sa.Column("sample", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("owner_id", "sample_key", name="uq_telegram_favorite_sample"),
        schema="public",
    )
    op.create_index("ix_telegram_favorites_owner", "telegram_color_favorites", ["owner_id", "created_at", "id"], schema="public")


def downgrade():
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM public.telegram_color_favorites) THEN RAISE EXCEPTION 'Telegram favorites exist; refusing to downgrade'; END IF; END $$")
    op.drop_table("telegram_color_favorites", schema="public")
    op.drop_column("user_settings", "telegram_media_consent", schema="public")
