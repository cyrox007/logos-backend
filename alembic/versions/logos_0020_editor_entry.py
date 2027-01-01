"""Private runtime editor entry, seeded explicitly by deployment operator."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_0020_editor_entry'
down_revision = 'logos_0019_reading_context'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('editor_entry_settings',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('path', sa.String(65), nullable=True),
        sa.Column('version', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('id = 1'),
        sa.CheckConstraint('(path IS NULL AND version = 0) OR (path IS NOT NULL AND version > 0)'))
    op.execute('INSERT INTO editor_entry_settings(id,version) VALUES(1,0)')


def downgrade():
    op.execute('LOCK TABLE editor_entry_settings IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editor_entry_settings WHERE version <> 0 OR path IS NOT NULL) THEN RAISE EXCEPTION 'Cannot remove configured editorial entry'; END IF; END $$""")
    op.drop_table('editor_entry_settings')
