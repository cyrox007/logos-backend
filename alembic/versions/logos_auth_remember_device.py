"""Opt-in bounded remembered editor sessions; existing sessions remain short."""
from alembic import op
import sqlalchemy as sa

revision = "logos_auth_remember_device"
down_revision = "logos_0027_private_sources"
branch_labels = None
depends_on = None

_SHORT = "expires_at > created_at AND expires_at <= created_at + interval '8 hours'"


def upgrade():
    op.add_column("editor_sessions", sa.Column("idle_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("ck_editor_sessions_lifetime", "editor_sessions", type_="check")
    op.create_check_constraint(
        "ck_editor_sessions_lifetime", "editor_sessions",
        "expires_at > created_at AND ("
        "(idle_expires_at IS NULL AND expires_at <= created_at + interval '8 hours') OR "
        "(idle_expires_at IS NOT NULL AND expires_at <= created_at + interval '30 days' "
        "AND idle_expires_at > created_at AND idle_expires_at <= expires_at))",
    )


def downgrade():
    op.execute("LOCK TABLE editor_sessions IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editor_sessions WHERE idle_expires_at IS NOT NULL)
                THEN RAISE EXCEPTION 'Remembered session history must be resolved before downgrade'; END IF; END $$""")
    op.drop_constraint("ck_editor_sessions_lifetime", "editor_sessions", type_="check")
    op.create_check_constraint("ck_editor_sessions_lifetime", "editor_sessions", _SHORT)
    op.drop_column("editor_sessions", "idle_expires_at")
