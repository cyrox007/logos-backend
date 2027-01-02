"""M13.5.2 durable private article source provenance on the initial draft."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0034_article_import_origin'
down_revision='logos_0033_markdown_notes'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('research_article_import_origins',
        sa.Column('publication_id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('provider',sa.String(24),nullable=False),
        sa.Column('document_key',sa.String(160),nullable=False),
        sa.Column('tab_key',sa.String(160),nullable=False),
        sa.Column('logical_role',sa.String(80),nullable=False),
        sa.Column('source_revision',sa.String(160),nullable=False),
        sa.Column('source_format',sa.String(8),nullable=False),
        sa.Column('source_sha256',sa.String(64),nullable=False),
        sa.Column('canonical_sha256',sa.String(64),nullable=False),
        sa.Column('request_hash',sa.String(64),nullable=False),
        sa.Column('original',sa.LargeBinary(),nullable=False),
        sa.Column('original_size',sa.Integer(),nullable=False),
        sa.Column('target_version',sa.Integer(),nullable=False),
        sa.Column('policy_version',sa.Integer(),nullable=False),
        sa.Column('conversion_manifest',JSONB(),nullable=True),
        sa.Column('image_manifest',JSONB(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint('owner_uid','provider','document_key','tab_key','logical_role',name='uq_article_import_origin'),
        sa.ForeignKeyConstraint(['publication_id','target_version'],['publication_draft_revisions.publication_id','publication_draft_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("""provider IN ('local','google_docs_export') AND length(document_key)>0 AND length(tab_key)>0
        AND length(logical_role)>0 AND length(source_revision)>0 AND target_version=1 AND original_size BETWEEN 1 AND 524288
        AND octet_length(original)=original_size AND source_sha256 ~ '^[0-9a-f]{64}$' AND canonical_sha256 ~ '^[0-9a-f]{64}$'
        AND request_hash ~ '^[0-9a-f]{64}$' AND jsonb_typeof(image_manifest)='array'
        AND jsonb_array_length(image_manifest)<=48 AND
        ((source_format IN ('text','html') AND policy_version=1 AND conversion_manifest IS NULL) OR
         (source_format='markdown' AND policy_version=2 AND conversion_manifest IS NOT NULL AND jsonb_typeof(conversion_manifest)='object'
          AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256'=canonical_sha256))""",name='ck_article_import_origin'))
    op.create_index('ix_article_origin_owner','research_article_import_origins',['owner_uid','publication_id'])


def downgrade():
    op.execute('LOCK TABLE editor_article_imports, research_article_import_origins IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_article_import_origins)
        OR EXISTS(SELECT 1 FROM editor_article_imports WHERE NOT completed AND payload ? 'origin')
        THEN RAISE EXCEPTION 'Cannot remove private article origin receipts or pending source imports'; END IF; END $$""")
    op.drop_table('research_article_import_origins')
