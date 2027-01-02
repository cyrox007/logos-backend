"""M13.7 typed private source shares immutable origin store with research and methodology."""
from alembic import op
import sqlalchemy as sa
revision='logos_0039_source_import'
down_revision='logos_0038_method_import'
branch_labels=None
depends_on=None
TABLE='research_registry_import_receipts'
COMMON="target_version=1 AND source_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND octet_length(original)=original_size"
RESEARCH="target_kind='research' AND research_id IS NOT NULL AND research_id=id AND methodology_id IS NULL AND original_size BETWEEN 1 AND 32000"
METHOD="target_kind='methodology' AND methodology_id IS NOT NULL AND methodology_id=id AND research_id IS NULL AND original_size BETWEEN 1 AND 32768"
OLD=COMMON+' AND (('+RESEARCH+') OR ('+METHOD+'))'
NEW=COMMON+" AND ((("+RESEARCH+") OR ("+METHOD+")) AND source_id IS NULL AND source_original_field IS NULL OR (target_kind='source' AND source_id IS NOT NULL AND source_id=id AND research_id IS NULL AND methodology_id IS NULL AND source_original_field IS NOT NULL AND source_original_field IN ('description','provenance','access_note','receipt-only') AND original_size BETWEEN 1 AND 32768))"


def upgrade():
    op.add_column(TABLE,sa.Column('source_id',sa.Uuid(),nullable=True))
    op.add_column(TABLE,sa.Column('source_original_field',sa.String(24),nullable=True))
    op.create_foreign_key('fk_import_private_source',TABLE,'editorial_sources',['source_id'],['id'],ondelete='RESTRICT')
    op.create_foreign_key('fk_import_private_source_revision',TABLE,'research_source_revisions',['source_id','target_version'],['source_id','version'],ondelete='RESTRICT')
    op.create_unique_constraint('uq_import_private_source',TABLE,['source_id'])
    op.drop_constraint('ck_registry_import_receipt',TABLE,type_='check')
    op.create_check_constraint('ck_registry_import_receipt',TABLE,NEW)


def downgrade():
    op.execute('LOCK TABLE research_registry_import_receipts IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_registry_import_receipts WHERE target_kind='source') THEN RAISE EXCEPTION 'Cannot remove private source originals'; END IF; END $$")
    op.drop_constraint('ck_registry_import_receipt',TABLE,type_='check')
    op.create_check_constraint('ck_registry_import_receipt',TABLE,OLD)
    op.drop_constraint('uq_import_private_source',TABLE,type_='unique')
    op.drop_constraint('fk_import_private_source_revision',TABLE,type_='foreignkey')
    op.drop_constraint('fk_import_private_source',TABLE,type_='foreignkey')
    op.drop_column(TABLE,'source_original_field');op.drop_column(TABLE,'source_id')
