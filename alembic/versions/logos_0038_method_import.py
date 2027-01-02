"""M13.7 methodology original extends single private typed receipt store and quota."""
from alembic import op
import sqlalchemy as sa
revision='logos_0038_method_import'
down_revision='logos_0037_research_import'
branch_labels=None
depends_on=None
TABLE='research_registry_import_receipts'
COMMON="target_version=1 AND source_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND octet_length(original)=original_size"
OLD=COMMON+' AND id=research_id AND original_size BETWEEN 1 AND 32000'
NEW=COMMON+""" AND ((target_kind='research' AND research_id IS NOT NULL AND research_id=id AND methodology_id IS NULL AND original_size BETWEEN 1 AND 32000)
    OR (target_kind='methodology' AND methodology_id IS NOT NULL AND methodology_id=id AND research_id IS NULL AND original_size BETWEEN 1 AND 32768))"""


def upgrade():
    op.add_column(TABLE,sa.Column('target_kind',sa.String(24),nullable=False,server_default='research'))
    op.add_column(TABLE,sa.Column('methodology_id',sa.Uuid(),nullable=True))
    op.alter_column(TABLE,'research_id',nullable=True)
    op.create_foreign_key('fk_import_methodology',TABLE,'methodologies',['methodology_id'],['id'],ondelete='RESTRICT')
    op.create_foreign_key('fk_import_methodology_revision',TABLE,'methodology_revisions',['methodology_id','target_version'],['methodology_id','version'],ondelete='RESTRICT')
    op.create_unique_constraint('uq_import_methodology',TABLE,['methodology_id'])
    op.drop_constraint('ck_registry_import_receipt',TABLE,type_='check')
    op.create_check_constraint('ck_registry_import_receipt',TABLE,NEW)


def downgrade():
    op.execute('LOCK TABLE research_registry_import_receipts IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_registry_import_receipts WHERE target_kind='methodology') THEN RAISE EXCEPTION 'Cannot remove private methodology originals'; END IF; END $$")
    op.drop_constraint('ck_registry_import_receipt',TABLE,type_='check')
    op.alter_column(TABLE,'research_id',nullable=False)
    op.create_check_constraint('ck_registry_import_receipt',TABLE,OLD)
    op.drop_constraint('uq_import_methodology',TABLE,type_='unique')
    op.drop_constraint('fk_import_methodology_revision',TABLE,type_='foreignkey')
    op.drop_constraint('fk_import_methodology',TABLE,type_='foreignkey')
    op.drop_column(TABLE,'methodology_id');op.drop_column(TABLE,'target_kind')
