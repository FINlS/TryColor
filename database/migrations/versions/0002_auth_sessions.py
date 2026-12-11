"""Track revocable sessions and one-time refresh tokens."""

from alembic import op
import sqlalchemy as sa

revision = "0002_auth_sessions"
down_revision = "0001_accounts_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("public.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("expires_at > created_at", name="ck_auth_sessions_expiry"),
        schema="public",
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"], schema="public")
    op.create_table(
        "refresh_tokens",
        sa.Column("token_hash", sa.LargeBinary(), primary_key=True),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("public.auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("octet_length(token_hash) = 32", name="ck_refresh_tokens_hash_length"),
        schema="public",
    )
    op.create_index(
        "ix_refresh_tokens_one_unused", "refresh_tokens", ["session_id"], unique=True,
        postgresql_where=sa.text("used_at IS NULL"), schema="public",
    )
    op.create_index("ix_refresh_tokens_session_id", "refresh_tokens", ["session_id"], schema="public")


def downgrade() -> None:
    op.drop_table("refresh_tokens", schema="public")
    op.drop_table("auth_sessions", schema="public")
