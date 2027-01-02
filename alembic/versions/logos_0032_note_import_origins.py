"""M13.1 durable private note origin and exact original revision receipts."""
from alembic import op
import sqlalchemy as sa
revision='logos_0032_note_import_origins'
down_revision='logos_0031_private_search'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('research_note_import_origins',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('provider',sa.String(24),nullable=False),
        sa.Column('document_key',sa.String(160),nullable=False),
        sa.Column('tab_key',sa.String(160),nullable=False),
        sa.Column('logical_role',sa.String(80),nullable=False),
        sa.Column('note_id',sa.Uuid(),sa.ForeignKey('author_notes.id',ondelete='RESTRICT'),nullable=False,unique=True),
        sa.Column('last_revision',sa.String(160),nullable=False),
        sa.Column('last_note_version',sa.Integer(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint('owner_uid','provider','document_key','tab_key','logical_role',name='uq_note_import_identity'),
        sa.UniqueConstraint('id','owner_uid','note_id',name='uq_note_import_owner_target'),
        sa.ForeignKeyConstraint(['note_id','last_note_version'],['author_note_revisions.note_id','author_note_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("provider IN ('local','google_docs_export') AND last_note_version>0 AND length(document_key)>0 AND length(tab_key)>0 AND length(logical_role)>0 AND length(last_revision)>0",name='ck_note_import_origin'))
    op.create_index('ix_note_import_origins_owner','research_note_import_origins',['owner_uid','id'])
    op.create_table('research_note_import_receipts',
        sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('origin_id',sa.Uuid(),nullable=False),sa.Column('owner_uid',sa.Uuid(),nullable=False),sa.Column('note_id',sa.Uuid(),nullable=False),
        sa.Column('source_revision',sa.String(160),nullable=False),sa.Column('source_sha256',sa.String(64),nullable=False),sa.Column('request_hash',sa.String(64),nullable=False),
        sa.Column('source_format',sa.String(8),nullable=False),sa.Column('policy_version',sa.Integer(),nullable=False),sa.Column('original',sa.LargeBinary(),nullable=False),sa.Column('original_size',sa.Integer(),nullable=False),sa.Column('target_version',sa.Integer(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['origin_id','owner_uid','note_id'],['research_note_import_origins.id','research_note_import_origins.owner_uid','research_note_import_origins.note_id'],ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['note_id','target_version'],['author_note_revisions.note_id','author_note_revisions.version'],ondelete='RESTRICT'),
        sa.UniqueConstraint('origin_id','source_revision',name='uq_note_import_source_revision'),
        sa.CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND source_format IN ('text','html') AND policy_version=1 AND original_size BETWEEN 1 AND 131072 AND octet_length(original)=original_size AND target_version>0",name='ck_note_import_receipt'))
    op.create_index('ix_note_import_receipts_owner','research_note_import_receipts',['owner_uid','id'])

def downgrade():
    op.execute('LOCK TABLE research_note_import_origins, research_note_import_receipts IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_note_import_origins) OR EXISTS(SELECT 1 FROM research_note_import_receipts) THEN RAISE EXCEPTION 'Cannot remove private note import origins and receipts'; END IF; END $$")
    op.drop_table('research_note_import_receipts');op.drop_table('research_note_import_origins')
