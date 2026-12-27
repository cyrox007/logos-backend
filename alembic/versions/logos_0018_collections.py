"""Ordered project/course collections with canonical publication references."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0018_collections'
down_revision='logos_0017_publication_types'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('editorial_collections',sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('slug',sa.String(100),nullable=False,unique=True),sa.Column('title',sa.String(200),nullable=False),
        sa.Column('description',sa.Text(),nullable=False),sa.Column('kind',sa.String(16),nullable=False),
        sa.Column('sort_order',sa.Integer(),nullable=False),sa.Column('is_visible',sa.Boolean(),nullable=False),
        sa.Column('sections',JSONB(),nullable=False),sa.Column('version',sa.Integer(),nullable=False),
        sa.CheckConstraint("kind IN ('project','course')"),sa.CheckConstraint('version>0'),sa.CheckConstraint('sort_order BETWEEN -10000 AND 10000'))
    op.create_index('ix_editorial_collections_sections','editorial_collections',['sections'],postgresql_using='gin',postgresql_where=sa.text('is_visible'))


def downgrade():
    op.execute('LOCK TABLE editorial_collections IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM editorial_collections) THEN RAISE EXCEPTION 'Cannot remove curated collections'; END IF; END $$")
    op.drop_table('editorial_collections')
