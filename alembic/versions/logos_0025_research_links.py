"""Private many-to-many links without changing target entities or public snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0025_research_links'
down_revision='logos_0024_author_notes'
branch_labels=None
depends_on=None
TARGETS={'work':'editorial_works','publication':'publications','note':'author_notes','research':'researches'}


def upgrade():
    op.add_column('researches',sa.Column('links_version',sa.Integer(),nullable=False,server_default='0'))
    op.create_check_constraint('ck_research_links_version','researches','links_version>=0')
    op.create_table('research_links',
        sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=False),
        *(sa.Column(kind+'_id',sa.Uuid(),sa.ForeignKey(target+'.id',ondelete='RESTRICT'),nullable=True) if kind!='research' else sa.Column('related_research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=True) for kind,target in TARGETS.items()),
        sa.Column('kind',sa.String(12),nullable=False),
        sa.Column('role',sa.String(16),nullable=False),
        sa.Column('position',sa.Integer(),nullable=False),
        sa.Column('locator',sa.String(1000),nullable=False),
        sa.Column('created_by',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("num_nonnulls(work_id,publication_id,note_id,related_research_id)=1 AND ((kind='work' AND work_id IS NOT NULL) OR (kind='publication' AND publication_id IS NOT NULL) OR (kind='note' AND note_id IS NOT NULL) OR (kind='research' AND related_research_id IS NOT NULL AND research_id<>related_research_id))",name='ck_research_link_target'),
        sa.CheckConstraint("position BETWEEN 0 AND 10000 AND ((kind='work' AND role IN ('primary','reference','part')) OR (kind='publication' AND role IN ('candidate','primary','part','reference')) OR (kind='note' AND role IN ('reference','evidence','question')) OR (kind='research' AND role IN ('related','continues','supports','contrasts')))",name='ck_research_link_role'))
    op.create_index('ix_research_links_owner_order','research_links',['research_id','position','id'])
    for kind in TARGETS:
        column='related_research_id' if kind=='research' else kind+'_id'
        op.create_index('uq_research_link_'+kind,'research_links',['research_id',column],unique=True,postgresql_where=sa.text(column+' IS NOT NULL'))
        op.create_index('ix_research_link_target_'+kind,'research_links',[column],postgresql_where=sa.text(column+' IS NOT NULL'))
    op.create_table('research_link_events',
        sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),
        sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('operation',sa.String(12),nullable=False),
        sa.Column('link',JSONB(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("version>0 AND operation IN ('link','unlink')",name='ck_research_link_event'))


def downgrade():
    op.execute('LOCK TABLE researches, research_links, research_link_events IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM research_links) OR EXISTS (SELECT 1 FROM research_link_events) OR EXISTS (SELECT 1 FROM researches WHERE links_version<>0) THEN RAISE EXCEPTION 'Cannot remove private research link history'; END IF; END $$")
    op.drop_table('research_link_events');op.drop_table('research_links')
    op.drop_constraint('ck_research_links_version','researches',type_='check');op.drop_column('researches','links_version')
