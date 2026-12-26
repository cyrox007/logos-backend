"""Explicit version-bound editorial review and scheduled publication."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_0016_review_schedule'
down_revision = 'logos_0015_site_settings'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('publication_editorial_workflow',
        sa.Column('publication_id', sa.Uuid(), sa.ForeignKey('publications.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('draft_version', sa.Integer(), nullable=False),
        sa.Column('state_version', sa.Integer(), nullable=False),
        sa.Column('workflow_version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('submitted_by', sa.Uuid()), sa.Column('approved_by', sa.Uuid()), sa.Column('scheduled_by', sa.Uuid()),
        sa.Column('scheduled_at', sa.DateTime(timezone=True)),
        sa.Column('include_images', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('note', sa.Text(), nullable=False, server_default=''),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('draft_version >= 0 AND state_version >= 0 AND workflow_version > 0', name='ck_workflow_versions'),
        sa.CheckConstraint("status IN ('submitted','approved','rejected','withdrawn','scheduled','published','stale','failed')", name='ck_workflow_status'),
        sa.CheckConstraint("status <> 'scheduled' OR (approved_by IS NOT NULL AND scheduled_by IS NOT NULL AND scheduled_at IS NOT NULL)", name='ck_workflow_schedule'))
    op.create_index('ix_workflow_due', 'publication_editorial_workflow', ['scheduled_at','publication_id'],
        postgresql_where=sa.text("status = 'scheduled'"))
    op.create_table('publication_editorial_workflow_events',
        sa.Column('id', sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column('publication_id', sa.Uuid(), nullable=False),
        sa.Column('workflow_version', sa.Integer(), nullable=False),
        sa.Column('draft_version', sa.Integer(), nullable=False), sa.Column('state_version', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(24), nullable=False), sa.Column('status', sa.String(16), nullable=False),
        sa.Column('actor_uid', sa.Uuid()), sa.Column('actor_label',sa.String(200),nullable=False), sa.Column('actor_kind', sa.String(16), nullable=False),
        sa.Column('scheduled_at', sa.DateTime(timezone=True)),
        sa.Column('include_images', sa.Boolean(), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('publication_id','workflow_version', name='uq_workflow_event_version'),
        sa.CheckConstraint("actor_kind IN ('editor','scheduler') AND (actor_kind <> 'editor' OR actor_uid IS NOT NULL)",name='ck_workflow_actor'))

def downgrade():
    op.execute('LOCK TABLE publication_editorial_workflow, publication_editorial_workflow_events IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM publication_editorial_workflow_events) OR EXISTS(SELECT 1 FROM publication_editorial_workflow) THEN RAISE EXCEPTION 'Cannot remove editorial workflow history'; END IF; END $$")
    op.drop_table('publication_editorial_workflow_events')
    op.drop_table('publication_editorial_workflow')
