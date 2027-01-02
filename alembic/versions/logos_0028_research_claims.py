"""Private tracked thoughts from exact note revisions; no publication side effect."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0028_research_claims'
down_revision='logos_0027_private_sources'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('research_claims',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('note_id',sa.Uuid(),nullable=False),sa.Column('note_version',sa.Integer(),nullable=False),
        sa.Column('kind',sa.String(20),nullable=False),sa.Column('title',sa.String(255),nullable=False),
        sa.Column('state',sa.String(16),nullable=False),sa.Column('verification',sa.String(16),nullable=False),
        sa.Column('priority',sa.SmallInteger(),nullable=True),sa.Column('position',sa.Integer(),nullable=False),
        sa.Column('outcome',sa.Text(),nullable=False),sa.Column('due_on',sa.Date(),nullable=True),
        sa.Column('version',sa.Integer(),nullable=False),sa.Column('creation_hash',sa.String(64),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['note_id','note_version'],['author_note_revisions.note_id','author_note_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("""note_version>0 AND version>0 AND kind IN ('question','hypothesis','thesis','argument','counterargument','check','action')
        AND state IN ('open','in_progress','deferred','completed','archived') AND verification IN ('unknown','pending','partial','verified','disputed','rejected')
        AND (priority IS NULL OR priority BETWEEN 0 AND 100) AND position BETWEEN 0 AND 10000 AND octet_length(outcome)<=16384
        AND creation_hash ~ '^[0-9a-f]{64}$'""",name='ck_research_claim'))
    op.create_index('ix_claims_research_order','research_claims',['research_id','position','id'])
    op.create_index('ix_claims_research_state','research_claims',['research_id','state','id'])
    op.create_table('research_claim_evidence',
        sa.Column('claim_id',sa.Uuid(),sa.ForeignKey('research_claims.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('use_id',sa.Uuid(),primary_key=True),sa.Column('use_version',sa.Integer(),nullable=False),
        sa.Column('purpose',sa.String(16),nullable=False),
        sa.ForeignKeyConstraint(['use_id','use_version'],['research_source_use_revisions.use_id','research_source_use_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("use_version>0 AND purpose IN ('supports','contradicts','context')",name='ck_claim_evidence'))
    op.create_table('research_claim_revisions',
        sa.Column('claim_id',sa.Uuid(),sa.ForeignKey('research_claims.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('snapshot',JSONB(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint('version>0',name='ck_claim_revision'))


def downgrade():
    op.execute('LOCK TABLE research_claims,research_claim_evidence,research_claim_revisions IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_claims) OR EXISTS(SELECT 1 FROM research_claim_evidence) OR EXISTS(SELECT 1 FROM research_claim_revisions) THEN RAISE EXCEPTION 'Cannot remove tracked private thought history'; END IF; END $$""")
    for name in ('research_claim_revisions','research_claim_evidence','research_claims'):op.drop_table(name)
