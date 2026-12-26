"""Versioned editorial attribution, metadata and bibliography."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = 'logos_0013_authors_sources'
down_revision = 'logos_0012_public_search'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('editorial_authors', sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('name', sa.String(255), nullable=False), sa.Column('biography', sa.Text(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False), sa.CheckConstraint('version > 0'))
    op.create_table('editorial_sources', sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('description', sa.String(1000), nullable=False), sa.Column('url', sa.String(2048), nullable=False),
        sa.Column('archive_reference', sa.String(1000), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False), sa.CheckConstraint('version > 0'))
    for name in ('publications', 'publication_draft_revisions', 'publication_published_revisions'):
        op.add_column(name, sa.Column('editorial_metadata', JSONB(none_as_null=True)))
    op.add_column('publications', sa.Column('edition_published_at', sa.DateTime(timezone=True)))
    op.execute('''UPDATE publications p SET edition_published_at = r.published_at
                  FROM publication_published_revisions r
                  WHERE r.publication_id=p.id AND r.version=p.published_version''')
    op.create_index('ix_publications_editorial_metadata', 'publications', ['editorial_metadata'],
        postgresql_using='gin', postgresql_where=sa.text('is_published'))
    op.drop_index('ix_publications_public_search', table_name='publications')
    op.execute("""CREATE INDEX ix_publications_public_search ON publications USING gin
        (to_tsvector('russian'::regconfig, coalesce(title, '') || ' ' ||
        regexp_replace(coalesce(content, ''), '<[^>]*>', ' ', 'g') || ' ' ||
        (coalesce(editorial_metadata->>'keywords', '') || ' ' ||
        coalesce(jsonb_path_query_array(editorial_metadata, '$.authors[*].name'::jsonpath)::text, '') || ' ' ||
        coalesce(editorial_metadata->>'abstract', '')))) WHERE is_published IS TRUE""")
    # Historic extra_data is deliberately untouched; unknown attribution is not invented.


def downgrade():
    op.execute('LOCK TABLE publications, publication_draft_revisions, publication_published_revisions, editorial_authors, editorial_sources IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM editorial_authors) OR EXISTS (SELECT 1 FROM editorial_sources) OR EXISTS (SELECT 1 FROM publications WHERE editorial_metadata IS NOT NULL) OR EXISTS (SELECT 1 FROM publication_draft_revisions WHERE editorial_metadata IS NOT NULL) OR EXISTS (SELECT 1 FROM publication_published_revisions WHERE editorial_metadata IS NOT NULL) THEN RAISE EXCEPTION 'Cannot remove versioned attribution'; END IF; END $$""")
    op.drop_index('ix_publications_public_search', table_name='publications')
    op.execute("""CREATE INDEX ix_publications_public_search ON publications USING gin
        (to_tsvector('russian'::regconfig, coalesce(title, '') || ' ' ||
        regexp_replace(coalesce(content, ''), '<[^>]*>', ' ', 'g'))) WHERE is_published IS TRUE""")
    op.drop_index('ix_publications_editorial_metadata', table_name='publications')
    op.drop_column('publications', 'edition_published_at')
    for name in ('publications', 'publication_draft_revisions', 'publication_published_revisions'):
        op.drop_column(name, 'editorial_metadata')
    op.drop_table('editorial_sources')
    op.drop_table('editorial_authors')
