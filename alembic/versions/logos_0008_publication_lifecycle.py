"""Preserve the live snapshot while a separate editorial revision evolves."""
from alembic import op
import sqlalchemy as sa

revision = 'logos_0008_publication_lifecycle'
down_revision = 'logos_0007_editor_login'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('publications', sa.Column('published_version', sa.Integer()))
    op.add_column('publications', sa.Column('publication_state_version', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('publications', sa.Column('archived_at', sa.DateTime(timezone=True)))
    op.create_check_constraint('ck_publication_published_version', 'publications', 'published_version IS NULL OR (published_version >= 0 AND published_version <= draft_version)')
    op.create_check_constraint('ck_publication_state_version', 'publications', 'publication_state_version >= 0')
    op.create_check_constraint('ck_publication_archive_private', 'publications', 'archived_at IS NULL OR NOT is_published')
    op.create_table('publication_published_revisions',
        sa.Column('publication_id', sa.Uuid(), sa.ForeignKey('publications.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('version', sa.Integer(), primary_key=True),
        sa.Column('title', sa.String(255), nullable=False), sa.Column('content', sa.Text(), nullable=False),
        sa.Column('category_id', sa.Uuid()),
        sa.Column('published_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint('version >= 0', name='ck_publication_published_revision_version'))
    # The existing publication columns are the authoritative public state. Do not infer missing history.
    op.execute('''INSERT INTO publication_published_revisions (publication_id, version, title, content, category_id, published_at)
                  SELECT id, draft_version, title, content, category_id, published_at FROM publications WHERE is_published''')
    op.execute('UPDATE publications SET published_version = draft_version WHERE is_published')


def downgrade():
    op.execute('LOCK TABLE publications, publication_published_revisions IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM publications WHERE publication_state_version <> 0 OR archived_at IS NOT NULL OR (published_version IS NOT NULL AND published_version <> draft_version)) THEN RAISE EXCEPTION 'Cannot downgrade active publication lifecycle'; END IF; END $$""")
    op.drop_table('publication_published_revisions')
    for name in ('ck_publication_archive_private','ck_publication_state_version','ck_publication_published_version'):
        op.drop_constraint(name,'publications',type_='check')
    for name in ('archived_at','publication_state_version','published_version'):
        op.drop_column('publications',name)
