"""Независимый пароль редактора и одноразовое подтверждение QR."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "logos_0007_editor_login"
down_revision = "logos_0006_public_images"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("editor_grants", sa.Column("login_name", sa.String(64)))
    op.add_column("editor_grants", sa.Column("password_digest", sa.String(255)))
    op.create_unique_constraint("uq_editor_grants_login_name", "editor_grants", ["login_name"])
    op.create_check_constraint(
        "ck_editor_grants_password_pair", "editor_grants",
        "(login_name IS NULL AND password_digest IS NULL) OR "
        "(login_name IS NOT NULL AND login_name ~ '^[a-z0-9][a-z0-9_.-]{2,63}$' "
        "AND password_digest IS NOT NULL AND password_digest LIKE '$argon2id$%')",
    )
    op.create_table(
        "editor_qr_logins",
        sa.Column("request_id", pg.UUID(), primary_key=True),
        sa.Column("browser_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_session", sa.String(64), sa.ForeignKey(
            "editor_sessions.token_digest", ondelete="CASCADE")),
    )
    op.create_index("ix_editor_qr_expires", "editor_qr_logins", ["expires_at"])


def downgrade():
    op.drop_table("editor_qr_logins")
    op.drop_constraint("ck_editor_grants_password_pair", "editor_grants", type_="check")
    op.drop_constraint("uq_editor_grants_login_name", "editor_grants", type_="unique")
    op.drop_column("editor_grants", "password_digest")
    op.drop_column("editor_grants", "login_name")
