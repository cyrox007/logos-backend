"""Central validated site settings and optimistic page editing."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = 'logos_0015_site_settings'
down_revision = 'logos_0014_media_library'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('site_settings',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('values', JSONB(), nullable=False),
        sa.CheckConstraint('id = 1 AND version >= 0'))
    op.execute('INSERT INTO site_settings (id, version, "values") VALUES (1, 0, \'{}\'::jsonb)')
    op.create_table('site_logo_snapshot',
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('site_settings.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('id', sa.Uuid(), nullable=False, unique=True),
        sa.Column('source_asset_id',sa.Uuid(),sa.ForeignKey('media_assets.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('mime_type',sa.String(20),nullable=False),
        sa.Column('image_bytes',sa.LargeBinary(),nullable=False),
        sa.Column('size_bytes',sa.Integer(),nullable=False),
        sa.Column('alt_text',sa.String(300),nullable=False),
        sa.CheckConstraint("mime_type IN ('image/png','image/jpeg','image/webp') AND size_bytes BETWEEN 1 AND 4194304 AND size_bytes=octet_length(image_bytes)"))
    op.add_column('pages', sa.Column('editorial_version', sa.Integer(), nullable=False, server_default='0'))

def downgrade():
    op.execute('LOCK TABLE site_settings, site_logo_snapshot, pages IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM site_settings WHERE version <> 0) OR EXISTS (SELECT 1 FROM site_logo_snapshot) OR EXISTS
      (SELECT 1 FROM pages WHERE editorial_version <> 0) THEN RAISE EXCEPTION 'Cannot remove edited site settings'; END IF; END $$""")
    op.drop_column('pages', 'editorial_version')
    op.drop_table('site_logo_snapshot')
    op.drop_table('site_settings')
