"""Bounded private article import staging; no public state until explicit publish."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = 'logos_0022_article_import'
down_revision = 'logos_0021_initial_draft'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('editor_article_imports',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('owner_uid', sa.Uuid(), sa.ForeignKey('users.uid', ondelete='CASCADE'), nullable=False),
        sa.Column('request_hash', sa.String(64), nullable=False),
        sa.Column('payload', JSONB(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('completed', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$' AND (completed = (payload IS NULL))", name='ck_article_import_state'))
    # Explicit owner+UID cancellation also covers a begin request still in flight.
    # Separate identity prevents a foreign UID becoming a disclosure oracle.
    op.create_table('editor_article_import_cancellations',
        sa.Column('owner_uid', sa.Uuid(), sa.ForeignKey('users.uid', ondelete='CASCADE'), primary_key=True),
        sa.Column('import_id', sa.Uuid(), primary_key=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_article_import_cancellation_expiry', 'editor_article_import_cancellations', ['expires_at'])
    op.create_index('ix_article_import_owner', 'editor_article_imports', ['owner_uid'])
    op.create_index('ix_article_import_expiry', 'editor_article_imports', ['expires_at'])
    op.create_table('editor_article_import_images',
        sa.Column('import_id', sa.Uuid(), sa.ForeignKey('editor_article_imports.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('key', sa.String(64), primary_key=True),
        sa.Column('normalized_sha256', sa.String(64), nullable=False),
        sa.Column('normalized_bytes', sa.Integer(), nullable=False),
        sa.Column('image_bytes', sa.LargeBinary(), nullable=True),
        sa.Column('asset_id', sa.Uuid(), nullable=True),
        sa.CheckConstraint("normalized_sha256 ~ '^[0-9a-f]{64}$' AND normalized_bytes BETWEEN 1 AND 4194304 AND (image_bytes IS NULL OR normalized_bytes=octet_length(image_bytes))", name='ck_article_import_image'))


def downgrade():
    op.execute('LOCK TABLE editor_article_imports, editor_article_import_images, editor_article_import_cancellations IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editor_article_imports WHERE NOT completed)
                THEN RAISE EXCEPTION 'Discard pending article imports before downgrade'; END IF; END $$""")
    op.drop_table('editor_article_import_cancellations')
    op.drop_table('editor_article_import_images')
    op.drop_table('editor_article_imports')
