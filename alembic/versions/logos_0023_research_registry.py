"""Private author research registry with immutable revisions; no public projection."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = 'logos_0023_research_registry'
down_revision = 'logos_0022_article_import'
branch_labels = None
depends_on = None

STATES = "'idea','collecting','researching','structuring','writing','proofreading','source_checking','completed','deferred','archived'"


def upgrade():
    op.create_table('researches',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('owner_uid', sa.Uuid(), sa.ForeignKey('users.uid', ondelete='RESTRICT'), nullable=False),
        sa.Column('type_id', sa.Uuid(), sa.ForeignKey('editorial_publication_types.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('title', sa.String(255), nullable=False),
        sa.Column('initial_intent', sa.Text(), nullable=False),
        sa.Column('subject', sa.Text(), nullable=False),
        sa.Column('motivation', sa.Text(), nullable=False),
        sa.Column('overview', sa.Text(), nullable=False),
        sa.Column('next_action', sa.Text(), nullable=False),
        sa.Column('readiness', sa.Text(), nullable=False),
        sa.Column('priority', sa.SmallInteger(), nullable=True),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('previous_status', sa.String(24), nullable=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('creation_hash', sa.String(64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(f'status IN ({STATES})', name='ck_research_status'),
        sa.CheckConstraint(f"(status='archived' AND previous_status IS NOT NULL AND previous_status IN ({STATES}) AND previous_status<>'archived') OR (status<>'archived' AND previous_status IS NULL)", name='ck_research_archive'),
        sa.CheckConstraint('priority BETWEEN 0 AND 100', name='ck_research_priority'),
        sa.CheckConstraint("version > 0 AND creation_hash ~ '^[0-9a-f]{64}$' AND (length(btrim(title))>0 OR length(btrim(initial_intent))>0)", name='ck_research_version'))
    op.create_index('ix_research_owner_updated', 'researches', ['owner_uid','updated_at','id'])
    op.create_index('ix_research_owner_status_updated', 'researches', ['owner_uid','status','updated_at','id'])
    op.create_table('research_revisions',
        sa.Column('research_id', sa.Uuid(), sa.ForeignKey('researches.id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('version', sa.Integer(), primary_key=True),
        sa.Column('actor_uid', sa.Uuid(), sa.ForeignKey('users.uid', ondelete='RESTRICT'), nullable=False),
        sa.Column('snapshot', JSONB(), nullable=False),
        sa.Column('operation', sa.String(12), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("version > 0 AND operation IN ('create','revise','archive','restore')", name='ck_research_revision'))


def downgrade():
    op.execute('LOCK TABLE researches, research_revisions IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM researches) OR EXISTS (SELECT 1 FROM research_revisions) THEN RAISE EXCEPTION 'Cannot remove private research history'; END IF; END $$")
    op.drop_table('research_revisions')
    op.drop_table('researches')
