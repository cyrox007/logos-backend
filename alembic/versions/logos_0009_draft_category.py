"""Keep the chosen working category separate from the current public URL."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_0009_draft_category'
down_revision = 'logos_0008_publication_lifecycle'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('publications', sa.Column('draft_category_id', sa.Uuid(), sa.ForeignKey('categories.id', ondelete='SET NULL')))
    op.execute('UPDATE publications SET draft_category_id = category_id')


def downgrade():
    op.execute('LOCK TABLE publications IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM publications WHERE draft_category_id IS DISTINCT FROM category_id) THEN RAISE EXCEPTION 'Cannot remove unpublished category changes'; END IF; END $$""")
    op.drop_column('publications', 'draft_category_id')
