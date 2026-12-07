"""Ограниченное хранилище приватных иллюстраций редактора."""
from alembic import op
import sqlalchemy as sa

revision = "logos_0005_private_media"
down_revision = "logos_0004_editor_access_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("media_assets", sa.Column("private_image", sa.LargeBinary(), nullable=True))
    op.create_check_constraint(
        "ck_private_image_only", "media_assets",
        "private_image IS NULL OR (NOT is_public AND mime_type IN ('image/png','image/jpeg') "
        "AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes = octet_length(private_image))",
    )


def downgrade() -> None:
    # Не допускаем тихую потерю загруженных изображений при откате схемы.
    op.execute("LOCK TABLE media_assets IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM media_assets WHERE private_image IS NOT NULL) THEN
            RAISE EXCEPTION 'Cannot remove nonempty editorial image storage';
        END IF;
    END $$""")
    op.drop_constraint("ck_private_image_only", "media_assets", type_="check")
    op.drop_column("media_assets", "private_image")
