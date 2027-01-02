"""One source and media identity with explicit private purpose and evidence history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision='logos_0027_private_sources'
down_revision='logos_0026_methodology'
branch_labels=None
depends_on=None


def upgrade():
    op.add_column('editorial_sources',sa.Column('scope',sa.String(18),nullable=False,server_default='shared'))
    op.add_column('editorial_sources',sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=True))
    op.create_check_constraint('ck_source_scope','editorial_sources',"(scope='shared' AND owner_uid IS NULL) OR (scope='research_private' AND owner_uid IS NOT NULL)")
    op.create_index('ix_source_private_owner','editorial_sources',['owner_uid','id'])
    op.create_table('research_source_details',
        sa.Column('source_id',sa.Uuid(),sa.ForeignKey('editorial_sources.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('kind',sa.String(24),nullable=False),sa.Column('provenance',sa.Text(),nullable=False),
        sa.Column('rights',sa.String(16),nullable=False),sa.Column('access_note',sa.Text(),nullable=False),
        sa.Column('creation_hash',sa.String(64),nullable=False),
        sa.CheckConstraint("kind IN ('scripture','patristic','church_document','scholarship','literature','film','series','anime','manga','game','localization','web','author_material','other') AND rights IN ('unknown','private','permission','public_domain','licensed') AND octet_length(provenance)<=8192 AND octet_length(access_note)<=8192 AND creation_hash ~ '^[0-9a-f]{64}$'",name='ck_private_source_details'))
    op.create_table('research_source_revisions',
        sa.Column('source_id',sa.Uuid(),sa.ForeignKey('editorial_sources.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('snapshot',JSONB(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint('version>0',name='ck_private_source_revision'))
    op.create_table('research_source_uses',
        sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('source_id',sa.Uuid(),sa.ForeignKey('editorial_sources.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('source_version',sa.Integer(),nullable=False),sa.Column('source_snapshot',JSONB(),nullable=False),
        sa.Column('note_id',sa.Uuid(),sa.ForeignKey('author_notes.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('locator',JSONB(),nullable=False),sa.Column('mode',sa.String(16),nullable=False),
        sa.Column('verification',sa.String(16),nullable=False),sa.Column('verification_note',sa.Text(),nullable=False),
        sa.Column('version',sa.Integer(),nullable=False),sa.Column('creation_hash',sa.String(64),nullable=False),
        sa.CheckConstraint("version>0 AND source_version>0 AND mode IN ('quote','paraphrase','observation') AND verification IN ('unknown','pending','verified','disputed','rejected') AND octet_length(verification_note)<=8192 AND creation_hash ~ '^[0-9a-f]{64}$'",name='ck_research_source_use'))
    op.create_index('ix_research_source_uses','research_source_uses',['research_id','id'])
    op.create_table('research_source_use_revisions',
        sa.Column('use_id',sa.Uuid(),sa.ForeignKey('research_source_uses.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('version',sa.Integer(),primary_key=True),sa.Column('actor_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=False),
        sa.Column('snapshot',JSONB(),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint('version>0',name='ck_source_use_revision'))
    op.add_column('media_assets',sa.Column('scope',sa.String(18),nullable=False,server_default='article_editor'))
    op.add_column('media_assets',sa.Column('owner_uid',sa.Uuid(),sa.ForeignKey('users.uid',ondelete='RESTRICT'),nullable=True))
    op.create_check_constraint('ck_media_scope','media_assets',"(scope='article_editor' AND owner_uid IS NULL) OR (scope='research_private' AND owner_uid IS NOT NULL AND is_public=false AND private_image IS NOT NULL)")
    op.create_index('ix_media_private_owner','media_assets',['owner_uid','id'])
    op.create_table('research_media_attachments',
        sa.Column('asset_id',sa.Uuid(),sa.ForeignKey('media_assets.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('research_id',sa.Uuid(),sa.ForeignKey('researches.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('note_id',sa.Uuid(),sa.ForeignKey('author_notes.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('source_id',sa.Uuid(),sa.ForeignKey('editorial_sources.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('raw_sha',sa.String(64),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("num_nonnulls(research_id,note_id,source_id)=1 AND raw_sha ~ '^[0-9a-f]{64}$'",name='ck_research_attachment_target'))
    for field in ('research_id','note_id','source_id'):
        op.create_index('ix_research_media_'+field,'research_media_attachments',[field])


def downgrade():
    op.execute('LOCK TABLE editorial_sources,research_source_details,research_source_revisions,research_source_uses,research_source_use_revisions,media_assets,research_media_attachments IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM editorial_sources WHERE scope<>'shared') OR EXISTS(SELECT 1 FROM media_assets WHERE scope<>'article_editor') OR EXISTS(SELECT 1 FROM research_source_details) OR EXISTS(SELECT 1 FROM research_source_revisions) OR EXISTS(SELECT 1 FROM research_source_uses) OR EXISTS(SELECT 1 FROM research_source_use_revisions) OR EXISTS(SELECT 1 FROM research_media_attachments) THEN RAISE EXCEPTION 'Cannot remove private source or attachment evidence'; END IF; END $$""")
    for name in ('research_media_attachments','research_source_use_revisions','research_source_uses','research_source_revisions','research_source_details'):op.drop_table(name)
    for name,check,index in [('media_assets','ck_media_scope','ix_media_private_owner'),('editorial_sources','ck_source_scope','ix_source_private_owner')]:
        op.drop_index(index,table_name=name);op.drop_constraint(check,name,type_='check');op.drop_column(name,'owner_uid');op.drop_column(name,'scope')
