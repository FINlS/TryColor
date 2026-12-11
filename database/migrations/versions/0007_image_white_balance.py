"""Remember manual white balance for photo estimates."""

from alembic import op
import sqlalchemy as sa

revision = "0007_image_white_balance"
down_revision = "0006_telegram_favorites"
branch_labels = None
depends_on = None


def upgrade():
    for column in ("wb_red", "wb_blue"):
        op.add_column("image_revisions", sa.Column(column, sa.SmallInteger(), nullable=False, server_default="100"), schema="public")
        op.create_check_constraint(f"ck_image_revisions_{column}", "image_revisions", f"{column} BETWEEN 50 AND 200", schema="public")


def downgrade():
    for column in ("wb_red", "wb_blue"):
        op.drop_constraint(f"ck_image_revisions_{column}", "image_revisions", schema="public")
        op.drop_column("image_revisions", column, schema="public")
