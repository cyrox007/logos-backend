"""Personal scoped external grants and bounded metadata-only audit."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_ai09_external_grants'
# Linear dependency on the current research-link schema.
down_revision = 'logos_0025_research_links'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('editor_external_grants',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='CASCADE'),nullable=False),
        sa.Column('client',sa.String(24),nullable=False,server_default='sites-personal'),
        sa.Column('request_id',sa.Uuid(),nullable=False),
        sa.Column('requested_hours',sa.Integer(),nullable=False),
        sa.Column('mode',sa.String(8),nullable=False),
        sa.Column('token_digest',sa.String(64),nullable=False,unique=True),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('expires_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('revoked_at',sa.DateTime(timezone=True),nullable=True),
        sa.Column('calls',sa.Integer(),nullable=False,server_default='0'),
        sa.UniqueConstraint('owner_uid','client','request_id',name='uq_external_grant_issue_request'),
        sa.CheckConstraint("client='sites-personal' AND requested_hours IN (1,4,24) AND mode IN ('read','drafts') AND token_digest ~ '^[0-9a-f]{64}$' AND calls BETWEEN 0 AND 300 AND expires_at > created_at",name='ck_external_grant_shape'))
    op.create_index('ix_editor_external_grants_owner','editor_external_grants',['owner_uid','created_at'])
    op.create_table('editor_external_audit',
        sa.Column('id',sa.BigInteger(),primary_key=True,autoincrement=True),
        sa.Column('grant_id',sa.Uuid(),sa.ForeignKey('editor_external_grants.id',ondelete='CASCADE'),nullable=False),
        sa.Column('action',sa.String(32),nullable=False),
        sa.Column('publication_id',sa.Uuid(),nullable=True),
        sa.Column('request_id',sa.Uuid(),nullable=True),
        sa.Column('request_hash',sa.String(64),nullable=True),
        sa.Column('version',sa.Integer(),nullable=True),
        sa.Column('state_version',sa.Integer(),nullable=True),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint('grant_id','request_id',name='uq_external_update_request'),
        sa.CheckConstraint("(request_id IS NULL AND request_hash IS NULL AND version IS NULL AND state_version IS NULL) OR (request_id IS NOT NULL AND publication_id IS NOT NULL AND request_hash IS NOT NULL AND request_hash ~ '^[0-9a-f]{64}$' AND version IS NOT NULL AND version >= 0 AND state_version IS NOT NULL AND state_version >= 0)",name='ck_external_audit_request'))
    op.create_index('ix_editor_external_audit_grant','editor_external_audit',['grant_id','created_at'])


def downgrade():
    op.execute('LOCK TABLE editor_external_grants, editor_external_audit IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editor_external_grants WHERE revoked_at IS NULL AND expires_at > clock_timestamp()) THEN RAISE EXCEPTION 'Revoke active external grants before downgrade'; END IF; END $$""")
    op.drop_table('editor_external_audit')
    op.drop_table('editor_external_grants')
