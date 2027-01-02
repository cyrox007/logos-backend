"""Private author inbox and immutable note captures, without public/media projection."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0024_author_notes'
down_revision='logos_0023_research_registry'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('author_notes',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('title',sa.String(255),nullable=False),
        sa.Column('content',sa.Text(),nullable=False),
        sa.Column('content_format',sa.String(8),nullable=False),
        sa.Column('provenance_kind',sa.String(24),nullable=True),
        sa.Column('provenance_detail',sa.Text(),nullable=False),
        sa.Column('observed_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('status',sa.String(12),nullable=False),
        sa.Column('previous_status',sa.String(12),nullable=True),
        sa.Column('version',sa.Integer(),nullable=False),
        sa.Column('creation_hash',sa.String(64),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("content_format IN ('text','html') AND version>0 AND creation_hash ~ '^[0-9a-f]{64}$' AND octet_length(content)<=131072",name='ck_author_note_content'),
        sa.CheckConstraint("provenance_kind IN ('author','dictation','quotation','paraphrase','editor_suggestion','ai_suggestion','unknown')",name='ck_author_note_provenance'),
        sa.CheckConstraint("(status='active' AND previous_status IS NULL) OR (status='archived' AND previous_status IS NOT NULL AND previous_status='active') OR (status='trashed' AND previous_status IS NOT NULL AND previous_status IN ('active','archived'))",name='ck_author_note_status'))
    op.create_index('ix_author_note_owner_updated','author_notes',['owner_uid','updated_at','id'])
    op.create_index('ix_author_note_owner_status_updated','author_notes',['owner_uid','status','updated_at','id'])
    op.create_table('author_note_revisions',
        sa.Column('note_id',sa.Uuid(),sa.ForeignKey('author_notes.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),
        sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('snapshot',JSONB(),nullable=False),
        sa.Column('operation',sa.String(12),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("version>0 AND operation IN ('create','revise','archive','trash','restore')",name='ck_author_note_revision'))


def downgrade():
    op.execute('LOCK TABLE author_notes, author_note_revisions IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM author_notes) OR EXISTS (SELECT 1 FROM author_note_revisions) THEN RAISE EXCEPTION 'Cannot remove private note history'; END IF; END $$")
    op.drop_table('author_note_revisions')
    op.drop_table('author_notes')
