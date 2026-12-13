"""Индивидуальный ключ входа для явно назначенного редактора."""
from alembic import op
import sqlalchemy as sa

revision = "logos_0004_editor_access_keys"
down_revision = "logos_0003_editor_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("editor_grants", sa.Column("access_key_digest", sa.String(64), nullable=True))
    op.create_check_constraint(
        "ck_editor_grants_access_key_digest", "editor_grants",
        "access_key_digest ~ '^[0-9a-f]{64}$'",
    )
    op.create_unique_constraint("uq_editor_grants_access_key_digest", "editor_grants", ["access_key_digest"])


def downgrade() -> None:
    op.execute("""
        UPDATE editor_sessions SET revoked_at=statement_timestamp()
        WHERE revoked_at IS NULL AND user_uid IN
            (SELECT user_uid FROM editor_grants WHERE access_key_digest IS NOT NULL)
    """)
    op.drop_constraint("uq_editor_grants_access_key_digest", "editor_grants", type_="unique")
    op.drop_constraint("ck_editor_grants_access_key_digest", "editor_grants", type_="check")
    op.drop_column("editor_grants", "access_key_digest")
