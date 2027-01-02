"""Private durable proposals on immutable saved draft revisions."""
from alembic import op
import sqlalchemy as sa

revision='logos_0030_change_proposals'
down_revision='logos_auth_remember_device'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('editorial_change_proposals',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('publication_id',sa.Uuid(),nullable=False),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('base_version',sa.Integer(),nullable=False),
        sa.Column('base_hash',sa.String(64),nullable=False),
        sa.Column('proposed_title',sa.String(255),nullable=False),
        sa.Column('proposed_content',sa.Text(),nullable=False),
        sa.Column('proposed_hash',sa.String(64),nullable=False),
        sa.Column('request_hash',sa.String(64),nullable=False),
        sa.Column('origin',sa.String(16),nullable=False,server_default='manual'),
        sa.Column('state',sa.String(16),nullable=False,server_default='pending'),
        sa.Column('accepted_version',sa.Integer(),nullable=True),
        sa.Column('decision_uid',sa.Uuid(),nullable=True,unique=True),
        sa.Column('decision_hash',sa.String(64),nullable=True),
        sa.Column('decided_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['publication_id','base_version'],['publication_draft_revisions.publication_id','publication_draft_revisions.version'],ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['publication_id','accepted_version'],['publication_draft_revisions.publication_id','publication_draft_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("""base_version>0 AND octet_length(proposed_content)<=524288 AND origin='manual'
        AND base_hash ~ '^[0-9a-f]{64}$' AND proposed_hash ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'
        AND ((state='pending' AND accepted_version IS NULL AND decision_uid IS NULL AND decision_hash IS NULL AND decided_at IS NULL)
        OR (state='accepted' AND accepted_version=base_version+1 AND decision_uid IS NOT NULL AND decision_hash ~ '^[0-9a-f]{64}$' AND decided_at IS NOT NULL)
        OR (state='rejected' AND accepted_version IS NULL AND decision_uid IS NOT NULL AND decision_hash ~ '^[0-9a-f]{64}$' AND decided_at IS NOT NULL))""",name='ck_editorial_change_proposal'))
    op.create_index('ix_proposals_owner_target','editorial_change_proposals',['owner_uid','publication_id','id'])


def downgrade():
    op.execute('LOCK TABLE editorial_change_proposals IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM editorial_change_proposals) THEN RAISE EXCEPTION 'Cannot remove private proposal history'; END IF; END $$")
    op.drop_table('editorial_change_proposals')
