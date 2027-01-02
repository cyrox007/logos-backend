"""M13.7.1 private exact research initial intent origin, atomic immutable receipt."""
from alembic import op
import sqlalchemy as sa
revision='logos_0037_research_import'
down_revision='logos_0036_note_docx_receipt'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('research_registry_import_receipts',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=False,unique=True),
        sa.Column('provider',sa.String(24),nullable=False),sa.Column('document_key',sa.String(160),nullable=False),
        sa.Column('tab_key',sa.String(160),nullable=False),sa.Column('logical_role',sa.String(80),nullable=False),
        sa.Column('source_revision',sa.String(160),nullable=False),sa.Column('source_sha256',sa.String(64),nullable=False),
        sa.Column('request_hash',sa.String(64),nullable=False),sa.Column('original',sa.LargeBinary(),nullable=False),
        sa.Column('original_size',sa.Integer(),nullable=False),sa.Column('target_version',sa.Integer(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['research_id','target_version'],['research_revisions.research_id','research_revisions.version'],ondelete='RESTRICT'),
        sa.UniqueConstraint('owner_uid','provider','document_key','tab_key','logical_role',name='uq_registry_import_origin'),
        sa.CheckConstraint("id=research_id AND target_version=1 AND source_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND original_size BETWEEN 1 AND 32000 AND octet_length(original)=original_size",name='ck_registry_import_receipt'),
        sa.CheckConstraint("provider IN ('local','google_docs_export') AND document_key ~ '^[A-Za-z0-9_.:-]+$' AND tab_key ~ '^[A-Za-z0-9_.:-]+$' AND logical_role ~ '^[A-Za-z0-9_.:-]+$' AND source_revision ~ '^[A-Za-z0-9_.:-]+$'",name='ck_registry_import_identity'))
    op.create_index('ix_registry_import_owner_date','research_registry_import_receipts',['owner_uid','created_at','id'])


def downgrade():
    op.execute('LOCK TABLE research_registry_import_receipts IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_registry_import_receipts) THEN RAISE EXCEPTION 'Cannot remove private research original receipts'; END IF; END $$")
    op.drop_table('research_registry_import_receipts')
