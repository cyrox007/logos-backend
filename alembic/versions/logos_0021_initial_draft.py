"""Private first-save request identity; legacy publications remain unmarked."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_0021_initial_draft'
down_revision = 'logos_0020_editor_entry'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('publications', sa.Column('creation_request_hash', sa.String(64), nullable=True))
    op.create_check_constraint('ck_publication_creation_request_hash', 'publications',
                               "creation_request_hash IS NULL OR creation_request_hash ~ '^[0-9a-f]{64}$'")


def downgrade():
    op.execute('LOCK TABLE publications IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM publications WHERE creation_request_hash IS NOT NULL)
                THEN RAISE EXCEPTION 'Cannot remove first-save request identities'; END IF; END $$""")
    op.drop_constraint('ck_publication_creation_request_hash', 'publications', type_='check')
    op.drop_column('publications', 'creation_request_hash')
