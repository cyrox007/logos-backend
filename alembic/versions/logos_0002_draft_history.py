"""Версии черновиков Логоса без изменения опубликованных материалов."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "logos_0002_draft_history"
down_revision = "logos_0001_editorial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "publications", sa.Column("draft_version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint("ck_publications_draft_version", "publications", "draft_version >= 0")
    op.create_table(
        "publication_draft_revisions",
        sa.Column("publication_id", pg.UUID(), sa.ForeignKey("publications.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("editor_uid", pg.UUID(), sa.ForeignKey("users.uid", ondelete="SET NULL")),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("version > 0", name="ck_publication_draft_revisions_version"),
    )


def downgrade() -> None:
    op.drop_table("publication_draft_revisions")
    op.drop_constraint("ck_publications_draft_version", "publications", type_="check")
    op.drop_column("publications", "draft_version")
