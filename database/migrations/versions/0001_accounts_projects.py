"""Create the account, user settings, and project tables."""

from alembic import op
import sqlalchemy as sa

revision = "0001_accounts_projects"
down_revision = None
branch_labels = None
depends_on = None


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint("email <> '' AND email = lower(btrim(email))", name="ck_users_normalized_email"),
        sa.CheckConstraint("password_hash <> ''", name="ck_users_password_hash"),
        schema="public",
    )
    op.create_table(
        "user_settings",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("public.users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("theme", sa.String(8), server_default="system", nullable=False),
        sa.Column("onboarding_complete", sa.Boolean(), server_default=sa.false(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("theme IN ('system', 'light', 'dark')", name="ck_user_settings_theme"),
        schema="public",
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("public.users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_projects_name"),
        schema="public",
    )
    op.create_index("ix_projects_user_updated_id", "projects", ["user_id", "updated_at", "id"], schema="public")


def downgrade() -> None:
    op.drop_table("projects", schema="public")
    op.drop_table("user_settings", schema="public")
    op.drop_table("users", schema="public")
