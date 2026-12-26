"""Typed media, private sources, versioned article and category covers."""
from alembic import op
import sqlalchemy as sa

revision = "logos_0014_media_library"
down_revision = "logos_0013_authors_sources"
branch_labels = None
depends_on = None

def upgrade():
    op.drop_constraint("ck_private_image_only", "media_assets", type_="check")
    op.create_check_constraint("ck_private_image_only", "media_assets",
        "private_image IS NULL OR (NOT is_public AND mime_type IN ('image/png','image/jpeg','image/webp','application/pdf') "
        "AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes=octet_length(private_image))")
    op.drop_constraint("ck_publication_image_bytes", "publication_image_snapshots", type_="check")
    op.create_check_constraint("ck_publication_image_bytes", "publication_image_snapshots",
        "mime_type IN ('image/png','image/jpeg','image/webp') AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes=octet_length(image_bytes)")
    for field in ("rights_holder", "source_note"):
        op.add_column("media_assets", sa.Column(field, sa.String(500), nullable=True))
    op.add_column("media_assets", sa.Column("metadata_version", sa.Integer(), nullable=False, server_default="0"))
    for table, field in (("publications","draft_cover_asset_id"), ("publications","published_cover_asset_id"),
                         ("publication_draft_revisions","cover_asset_id"), ("publication_published_revisions","cover_asset_id")):
        op.add_column(table, sa.Column(field, sa.Uuid(), sa.ForeignKey("media_assets.id", ondelete="RESTRICT")))
        op.create_index(f"ix_{table}_{field}", table, [field])
    op.create_table("category_cover_snapshots",
        sa.Column("category_id", sa.Uuid(), sa.ForeignKey("categories.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("source_asset_id", sa.Uuid(), sa.ForeignKey("media_assets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("mime_type", sa.String(20), nullable=False),
        sa.Column("image_bytes", sa.LargeBinary(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("alt_text", sa.String(300), nullable=False, server_default=""),
        sa.CheckConstraint("mime_type IN ('image/png','image/jpeg','image/webp') AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes=octet_length(image_bytes)", name="ck_category_cover_image"))
    op.add_column("publication_image_snapshots", sa.Column("alt_text", sa.String(300), nullable=False, server_default=""))

def downgrade():
    op.execute("LOCK TABLE media_assets, publications, publication_draft_revisions, publication_published_revisions, publication_image_snapshots, category_cover_snapshots IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT 1 FROM media_assets WHERE mime_type IN ('image/webp','application/pdf') OR metadata_version<>0)
       OR EXISTS(SELECT 1 FROM publication_image_snapshots WHERE mime_type='image/webp' OR alt_text<>'')
       OR EXISTS(SELECT 1 FROM publications WHERE draft_cover_asset_id IS NOT NULL OR published_cover_asset_id IS NOT NULL)
       OR EXISTS(SELECT 1 FROM publication_draft_revisions WHERE cover_asset_id IS NOT NULL)
       OR EXISTS(SELECT 1 FROM publication_published_revisions WHERE cover_asset_id IS NOT NULL)
       OR EXISTS(SELECT 1 FROM category_cover_snapshots)
      THEN RAISE EXCEPTION 'Cannot remove extended media or cover history'; END IF;
    END $$""")
    op.drop_column("publication_image_snapshots","alt_text")
    op.drop_table("category_cover_snapshots")
    for table, field in (("publications","draft_cover_asset_id"), ("publications","published_cover_asset_id"),
                         ("publication_draft_revisions","cover_asset_id"), ("publication_published_revisions","cover_asset_id")):
        op.drop_index(f"ix_{table}_{field}", table_name=table)
        op.drop_column(table,field)
    for field in ("rights_holder","source_note","metadata_version"):
        op.drop_column("media_assets",field)
    op.drop_constraint("ck_publication_image_bytes","publication_image_snapshots",type_="check")
    op.create_check_constraint("ck_publication_image_bytes","publication_image_snapshots",
        "mime_type IN ('image/png','image/jpeg') AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes=octet_length(image_bytes)")
    op.drop_constraint("ck_private_image_only","media_assets",type_="check")
    op.create_check_constraint("ck_private_image_only","media_assets",
        "private_image IS NULL OR (NOT is_public AND mime_type IN ('image/png','image/jpeg') AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes=octet_length(private_image))")
