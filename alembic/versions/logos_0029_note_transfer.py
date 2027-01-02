"""Private, immutable provenance for explicit note-to-draft transfers."""
from alembic import op
import sqlalchemy as sa

revision='logos_0029_note_transfer'
down_revision='logos_0028_research_claims'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('note_transfer_events',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('publication_id',sa.Uuid(),nullable=False),
        sa.Column('base_version',sa.Integer(),nullable=False),
        sa.Column('base_state_version',sa.Integer(),nullable=False),
        sa.Column('new_version',sa.Integer(),nullable=False),
        sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('note_id',sa.Uuid(),nullable=False),
        sa.Column('note_version',sa.Integer(),nullable=False),
        sa.Column('start_offset',sa.Integer(),nullable=False),
        sa.Column('end_offset',sa.Integer(),nullable=False),
        sa.Column('insert_offset',sa.Integer(),nullable=False),
        sa.Column('fragment_sha256',sa.String(64),nullable=False),
        sa.Column('request_hash',sa.String(64),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['publication_id','base_version'],['publication_draft_revisions.publication_id','publication_draft_revisions.version'],ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['publication_id','new_version'],['publication_draft_revisions.publication_id','publication_draft_revisions.version'],ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['note_id','note_version'],['author_note_revisions.note_id','author_note_revisions.version'],ondelete='RESTRICT'),
        sa.UniqueConstraint('publication_id','new_version'),
        sa.CheckConstraint("base_version>0 AND base_state_version>=0 AND new_version=base_version+1 AND note_version>0 AND start_offset>=0 AND end_offset>start_offset AND insert_offset>=0 AND fragment_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'",name='ck_note_transfer_event'))


def downgrade():
    op.execute('LOCK TABLE note_transfer_events IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM note_transfer_events) THEN RAISE EXCEPTION 'Cannot remove private note transfer provenance'; END IF; END $$")
    op.drop_table('note_transfer_events')
