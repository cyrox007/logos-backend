"""Копии иллюстраций, явно опубликованных вместе со статьёй."""
from alembic import op
import sqlalchemy as sa

revision = "logos_0006_public_images"
down_revision = "logos_0005_private_media"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "publication_image_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("publication_id", sa.Uuid(), sa.ForeignKey("publications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_asset_id", sa.Uuid(), nullable=False),
        sa.Column("mime_type", sa.String(20), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("image_bytes", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint("publication_id", "source_asset_id", name="uq_publication_image_source"),
        sa.CheckConstraint("mime_type IN ('image/png','image/jpeg') AND size_bytes BETWEEN 1 AND 4194304 "
                           "AND size_bytes = octet_length(image_bytes)", name="ck_publication_image_bytes"),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE publication_image_snapshots IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM publication_image_snapshots) THEN
            RAISE EXCEPTION 'Cannot remove nonempty published image storage';
        END IF;
    END $$""")
    op.drop_table("publication_image_snapshots")
