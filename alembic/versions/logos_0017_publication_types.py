"""Configurable publication types; classification is stored with existing revisions."""
from uuid import UUID
from alembic import op
import sqlalchemy as sa

revision='logos_0017_publication_types'
down_revision='logos_0016_review_schedule'
branch_labels=None
depends_on=None


def upgrade():
    kinds=op.create_table('editorial_publication_types',
        sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('name',sa.String(100),nullable=False),
        sa.Column('review_date_applicable',sa.Boolean(),nullable=False),
        sa.Column('version',sa.Integer(),nullable=False),sa.CheckConstraint('version > 0'))
    # These are editable registry records, not publication claims or public content.
    op.bulk_insert(kinds,[{'id':UUID(int=i),'name':name,'review_date_applicable':checked,'version':1}
        for i,(name,checked) in enumerate([('Статья',False),('Анализ произведения',False),('Инструкция',True),('Методическое пособие',True)],1)])


def downgrade():
    op.execute('LOCK TABLE editorial_publication_types, publications, publication_draft_revisions, publication_published_revisions IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editorial_publication_types WHERE version<>1 OR id NOT IN ('00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000002','00000000-0000-0000-0000-000000000003','00000000-0000-0000-0000-000000000004')) OR EXISTS (SELECT 1 FROM publications WHERE editorial_metadata ? 'classification') OR EXISTS (SELECT 1 FROM publication_draft_revisions WHERE editorial_metadata ? 'classification') OR EXISTS (SELECT 1 FROM publication_published_revisions WHERE editorial_metadata ? 'classification') THEN RAISE EXCEPTION 'Cannot remove publication classification history'; END IF; END $$""")
    op.drop_table('editorial_publication_types')
