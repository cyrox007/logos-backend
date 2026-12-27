"""Editorial works and optional structured source attribution."""
from alembic import op
import sqlalchemy as sa

revision='logos_0019_reading_context'
down_revision='logos_0018_collections'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('editorial_works',sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('title',sa.String(255),nullable=False),
        sa.Column('kind',sa.String(20),nullable=False),sa.Column('year',sa.Integer()),sa.Column('genre',sa.String(200),nullable=False),
        sa.Column('creators',sa.Text(),nullable=False),sa.Column('characters',sa.Text(),nullable=False),sa.Column('questions',sa.Text(),nullable=False),
        sa.Column('version',sa.Integer(),nullable=False),sa.CheckConstraint('version>0'),sa.CheckConstraint('year IS NULL OR year BETWEEN 1 AND 2200'),
        sa.CheckConstraint("kind IN ('film','series','game','literature','animation','music','other')"))
    op.add_column('editorial_sources',sa.Column('author_id',sa.Uuid(),sa.ForeignKey('editorial_authors.id')))
    op.add_column('editorial_sources',sa.Column('work_title',sa.String(500)))
    op.add_column('editorial_sources',sa.Column('edition',sa.String(1000)))

def downgrade():
    op.execute('LOCK TABLE editorial_works, editorial_sources, publications, publication_draft_revisions, publication_published_revisions IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editorial_works) OR EXISTS (SELECT 1 FROM editorial_sources WHERE author_id IS NOT NULL OR work_title IS NOT NULL OR edition IS NOT NULL) OR EXISTS (SELECT 1 FROM publications WHERE editorial_metadata ? 'reading_context') OR EXISTS (SELECT 1 FROM publication_draft_revisions WHERE editorial_metadata ? 'reading_context') OR EXISTS (SELECT 1 FROM publication_published_revisions WHERE editorial_metadata ? 'reading_context') THEN RAISE EXCEPTION 'Cannot remove reading context'; END IF; END $$""")
    for field in ('edition','work_title','author_id'):op.drop_column('editorial_sources',field)
    op.drop_table('editorial_works')
