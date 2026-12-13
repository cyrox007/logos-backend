"""Явный допуск редактора и отдельное хранилище редакционных сессий."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "logos_0003_editor_sessions"
down_revision = "logos_0002_draft_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "editor_grants",
        sa.Column("user_uid", pg.UUID(), sa.ForeignKey("users.uid", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "editor_sessions",
        sa.Column("token_digest", sa.String(64), primary_key=True),
        sa.Column("user_uid", pg.UUID(), sa.ForeignKey("editor_grants.user_uid", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("token_digest ~ '^[0-9a-f]{64}$'", name="ck_editor_sessions_digest"),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '8 hours'",
            name="ck_editor_sessions_lifetime",
        ),
    )
    op.create_index("ix_editor_sessions_user", "editor_sessions", ["user_uid"])
    op.create_index("ix_editor_sessions_expires", "editor_sessions", ["expires_at"])


def downgrade() -> None:
    op.drop_table("editor_sessions")
    op.drop_table("editor_grants")
