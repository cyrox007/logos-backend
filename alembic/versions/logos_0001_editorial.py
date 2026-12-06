"""Initialize the standalone Logos editorial schema."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "logos_0001_editorial"
down_revision = "68ffbac98f22"
branch_labels = None
depends_on = None


def pk():
    return sa.Column("id", pg.UUID(), primary_key=True)


def dates():
    return [sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
            for name in ("created_at", "updated_at")]


def flag(name, default=False):
    return sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true() if default else sa.false())


def upgrade():
    op.create_table("categories", pk(),
        sa.Column("slug", sa.String(255), nullable=False, unique=True),
        sa.Column("title", sa.String(50), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("seo_title", sa.String(255)),
        sa.Column("seo_description", sa.Text()),
        sa.Column("parent_id", pg.UUID(), sa.ForeignKey("categories.id", ondelete="RESTRICT")),
        *dates())
    op.create_table("publications", pk(),
        sa.Column("slug", sa.String(255), nullable=False, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source_type", sa.String(50), nullable=False),
        sa.Column("extra_data", pg.JSONB()),
        sa.Column("category_id", pg.UUID(), sa.ForeignKey("categories.id", ondelete="SET NULL")),
        sa.Column("published_at", sa.DateTime(timezone=True)), flag("is_published"), *dates())
    op.create_index("ix_publications_public_timeline", "publications", ["published_at", "id"],
                    postgresql_where=sa.text("is_published"))
    op.create_table("pages", pk(),
        sa.Column("slug", sa.String(120), nullable=False, unique=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("seo_title", sa.String(255)),
        sa.Column("seo_description", sa.Text()),
        flag("is_published"), *dates())
    op.create_table("page_blocks", pk(),
        sa.Column("page_id", pg.UUID(), sa.ForeignKey("pages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("block_type", sa.String(80), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("settings", pg.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        flag("is_enabled", True), *dates())
    op.create_index("ix_page_blocks_order", "page_blocks", ["page_id", "position", "id"])
    op.create_table("media_assets", pk(),
        sa.Column("storage_key", sa.String(255), nullable=False, unique=True),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("extension", sa.String(16), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("alt_text", sa.String(500)),
        flag("is_public"), *dates(),
        sa.CheckConstraint("size_bytes >= 0", name="ck_media_size_nonnegative"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_media_sha256_hex"))
    op.create_index("ix_media_sha256", "media_assets", ["sha256"])


def downgrade():
    for table in ("media_assets", "page_blocks", "pages", "publications", "categories"):
        op.drop_table(table)
