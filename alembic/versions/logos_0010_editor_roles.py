"""Explicit editorial roles, ownership and administrative audit."""
from alembic import op
import sqlalchemy as sa

revision = "logos_0010_editor_roles"
down_revision = "logos_0009_draft_category"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("editor_only", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("editor_sessions", sa.Column("session_uid", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")))
    op.create_unique_constraint("uq_editor_session_uid", "editor_sessions", ["session_uid"])
    op.add_column("editor_grants", sa.Column("editor_role", sa.String(16), nullable=False, server_default="editor"))
    op.add_column("editor_grants", sa.Column("blocked", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_check_constraint("ck_editor_role", "editor_grants",
                               "editor_role IN ('admin','chief','editor','author','corrector')")
    op.add_column("publications", sa.Column("owner_uid", sa.Uuid(), sa.ForeignKey("users.uid", ondelete="SET NULL")))
    op.create_index("ix_publication_editor_owner", "publications", ["owner_uid"])
    op.create_table("editor_admin_audit",
                    sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
                    sa.Column("actor_uid", sa.Uuid(), nullable=False),
                    sa.Column("target_uid", sa.Uuid(), nullable=False),
                    sa.Column("action", sa.String(32), nullable=False),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    op.execute("LOCK TABLE editor_grants, publications, editor_admin_audit IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT 1 FROM editor_grants WHERE editor_role <> 'editor' OR blocked)
         OR EXISTS(SELECT 1 FROM publications WHERE owner_uid IS NOT NULL)
         OR EXISTS(SELECT 1 FROM editor_admin_audit)
         OR EXISTS(SELECT 1 FROM users WHERE editor_only)
      THEN RAISE EXCEPTION 'Cannot remove editorial ACL or audit'; END IF;
    END $$""")
    op.drop_table("editor_admin_audit")
    op.drop_index("ix_publication_editor_owner", table_name="publications")
    op.drop_column("publications", "owner_uid")
    op.drop_constraint("ck_editor_role", "editor_grants", type_="check")
    op.drop_column("editor_grants", "blocked")
    op.drop_column("editor_grants", "editor_role")
    op.drop_constraint("uq_editor_session_uid", "editor_sessions", type_="unique")
    op.drop_column("editor_sessions", "session_uid")
    op.drop_column("users", "editor_only")
