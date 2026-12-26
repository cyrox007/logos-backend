"""Indexed Russian full-text search over the current public reading snapshot."""
from alembic import op

revision = 'logos_0012_public_search'
down_revision = 'logos_0011_category_management'
branch_labels = None
depends_on = None

def upgrade():
    op.execute("""CREATE INDEX ix_publications_public_search ON publications USING gin
        (to_tsvector('russian'::regconfig, coalesce(title, '') || ' ' ||
        regexp_replace(coalesce(content, ''), '<[^>]*>', ' ', 'g'))) WHERE is_published IS TRUE""")

def downgrade():
    op.drop_index('ix_publications_public_search', table_name='publications')
