"""Private configurable directions, versioned methodology and explicit revision pins."""
from uuid import UUID
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0026_methodology'
down_revision='logos_0025_research_links'
branch_labels=None
depends_on=None
DEFAULTS=('Нравственное богословие','Догматическое богословие','Сравнительное богословие и религиоведение','Философская критика')


def upgrade():
    op.add_column('researches',sa.Column('methodology_version',sa.Integer(),nullable=False,server_default='0'))
    op.create_check_constraint('ck_research_methodology_version','researches','methodology_version>=0')
    dirs=op.create_table('research_directions',sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=True),
        sa.Column('name',sa.String(150),nullable=False),sa.Column('description',sa.Text(),nullable=False),
        sa.Column('status',sa.String(12),nullable=False),sa.Column('version',sa.Integer(),nullable=False),
        sa.Column('creation_hash',sa.String(64),nullable=True),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("version>0 AND length(btrim(name))>0 AND status IN ('active','archived') AND ((owner_uid IS NULL AND creation_hash IS NULL AND version=1 AND status='active') OR (owner_uid IS NOT NULL AND creation_hash IS NOT NULL AND creation_hash ~ '^[0-9a-f]{64}$'))",name='ck_research_direction'))
    op.create_index('ix_research_direction_owner','research_directions',['owner_uid','status','id'])
    dr=op.create_table('research_direction_revisions',sa.Column('direction_id',sa.Uuid(),sa.ForeignKey('research_directions.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=True),
        sa.Column('snapshot',JSONB(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),sa.CheckConstraint('version>0',name='ck_direction_revision'))
    from datetime import datetime,timezone
    stamp=datetime.now(timezone.utc)
    for i,name in enumerate(DEFAULTS,1):
        uid=UUID(int=0x100+i)
        op.bulk_insert(dirs,[{'id':uid,'owner_uid':None,'name':name,'description':'','status':'active','version':1,'creation_hash':None,'created_at':stamp,'updated_at':stamp}])
        op.bulk_insert(dr,[{'direction_id':uid,'version':1,'actor_uid':None,'snapshot':{'id':str(uid),'name':name,'description':'','status':'active','version':1,'is_default':True,'created_at':stamp.isoformat(),'updated_at':stamp.isoformat()},'created_at':stamp}])
    op.create_table('methodologies',sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('kind',sa.String(16),nullable=False),sa.Column('title',sa.String(255),nullable=False),
        sa.Column('body',sa.Text(),nullable=False),sa.Column('checklist',JSONB(),nullable=False),
        sa.Column('direction_id',sa.Uuid(),nullable=True),sa.Column('direction_version',sa.Integer(),nullable=True),
        sa.Column('status',sa.String(12),nullable=False),sa.Column('version',sa.Integer(),nullable=False),sa.Column('creation_hash',sa.String(64),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['direction_id','direction_version'],['research_direction_revisions.direction_id','research_direction_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("version>0 AND status IN ('active','archived') AND kind IN ('general','direction','template','criteria','position','instruction') AND length(btrim(title))>0 AND octet_length(body)<=32768 AND jsonb_typeof(checklist)='array' AND jsonb_array_length(checklist)<=50 AND ((direction_id IS NULL)=(direction_version IS NULL)) AND creation_hash ~ '^[0-9a-f]{64}$'",name='ck_methodology'))
    op.create_index('ix_methodology_owner','methodologies',['owner_uid','status','id'])
    op.create_table('methodology_revisions',sa.Column('methodology_id',sa.Uuid(),sa.ForeignKey('methodologies.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('snapshot',JSONB(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),sa.CheckConstraint('version>0',name='ck_methodology_revision'))
    op.create_table('research_methodology_pins',sa.Column('id',sa.Uuid(),primary_key=True),
        sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('kind',sa.String(12),nullable=False),sa.Column('direction_id',sa.Uuid(),nullable=True),sa.Column('direction_version',sa.Integer(),nullable=True),
        sa.Column('methodology_id',sa.Uuid(),nullable=True),sa.Column('methodology_revision',sa.Integer(),nullable=True),
        sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['direction_id','direction_version'],['research_direction_revisions.direction_id','research_direction_revisions.version'],ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['methodology_id','methodology_revision'],['methodology_revisions.methodology_id','methodology_revisions.version'],ondelete='RESTRICT'),
        sa.CheckConstraint("(kind='direction' AND direction_id IS NOT NULL AND direction_version IS NOT NULL AND methodology_id IS NULL AND methodology_revision IS NULL) OR (kind='methodology' AND methodology_id IS NOT NULL AND methodology_revision IS NOT NULL AND direction_id IS NULL AND direction_version IS NULL)",name='ck_methodology_pin'))
    op.create_index('uq_methodology_pin_direction','research_methodology_pins',['research_id','direction_id'],unique=True,postgresql_where=sa.text('direction_id IS NOT NULL'))
    op.create_index('uq_methodology_pin_entry','research_methodology_pins',['research_id','methodology_id'],unique=True,postgresql_where=sa.text('methodology_id IS NOT NULL'))
    op.create_index('ix_methodology_pins_research','research_methodology_pins',['research_id','id'])
    op.create_table('research_methodology_events',sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('operation',sa.String(12),nullable=False),sa.Column('pin',JSONB(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("version>0 AND operation IN ('pin','unpin')",name='ck_methodology_pin_event'))


def downgrade():
    op.execute('LOCK TABLE researches,research_directions,research_direction_revisions,methodologies,methodology_revisions,research_methodology_pins,research_methodology_events IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM research_directions WHERE owner_uid IS NOT NULL) OR EXISTS (SELECT 1 FROM methodologies) OR EXISTS (SELECT 1 FROM research_methodology_pins) OR EXISTS (SELECT 1 FROM research_methodology_events) OR EXISTS (SELECT 1 FROM researches WHERE methodology_version<>0) THEN RAISE EXCEPTION 'Cannot remove private methodology history'; END IF; END $$")
    for name in ('research_methodology_events','research_methodology_pins','methodology_revisions','methodologies','research_direction_revisions','research_directions'):op.drop_table(name)
    op.drop_constraint('ck_research_methodology_version','researches',type_='check');op.drop_column('researches','methodology_version')
