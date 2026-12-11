"""Allow Telegram-owned projects without collecting email or passwords."""

from alembic import op
import sqlalchemy as sa

revision = "0003_telegram_accounts"
down_revision = "0002_auth_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("telegram_user_id", sa.BigInteger()), schema="public")
    op.alter_column("users", "email", nullable=True, schema="public")
    op.alter_column("users", "password_hash", nullable=True, schema="public")
    op.create_unique_constraint("uq_users_telegram_id", "users", ["telegram_user_id"], schema="public")
    op.create_check_constraint(
        "ck_users_login_method", "users",
        "(telegram_user_id IS NULL AND email IS NOT NULL AND password_hash IS NOT NULL) OR "
        "(telegram_user_id IS NOT NULL AND telegram_user_id > 0 AND email IS NULL AND password_hash IS NULL)",
        schema="public",
    )


def downgrade() -> None:
    # NOT NULL fails transactionally if Telegram accounts still exist; do not delete their projects.
    op.alter_column("users", "email", nullable=False, schema="public")
    op.alter_column("users", "password_hash", nullable=False, schema="public")
    op.drop_constraint("ck_users_login_method", "users", schema="public")
    op.drop_constraint("uq_users_telegram_id", "users", schema="public")
    op.drop_column("users", "telegram_user_id", schema="public")
