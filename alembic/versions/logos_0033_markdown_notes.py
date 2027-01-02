"""M13.2 durable Markdown conversion manifest alongside exact original bytes."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='logos_0033_markdown_notes'
down_revision='logos_0032_note_import_origins'
branch_labels=None;depends_on=None
COMMON="source_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND original_size BETWEEN 1 AND 131072 AND octet_length(original)=original_size AND target_version>0"
OLD=COMMON+" AND source_format IN ('text','html') AND policy_version=1"
NEW=COMMON+" AND ((source_format IN ('text','html') AND policy_version=1 AND converted_sha256 IS NULL AND conversion_manifest IS NULL) OR (source_format='markdown' AND policy_version=2 AND converted_sha256 IS NOT NULL AND converted_sha256 ~ '^[0-9a-f]{64}$' AND conversion_manifest IS NOT NULL AND jsonb_typeof(conversion_manifest)='object' AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256'=converted_sha256))"

def upgrade():
    op.add_column('research_note_import_receipts',sa.Column('converted_sha256',sa.String(64),nullable=True))
    op.add_column('research_note_import_receipts',sa.Column('conversion_manifest',JSONB(),nullable=True))
    op.drop_constraint('ck_note_import_receipt','research_note_import_receipts',type_='check')
    op.create_check_constraint('ck_note_import_receipt','research_note_import_receipts',NEW)

def downgrade():
    op.execute('LOCK TABLE research_note_import_receipts IN ACCESS EXCLUSIVE MODE')
    op.execute("DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_note_import_receipts WHERE source_format='markdown') THEN RAISE EXCEPTION 'Cannot remove private Markdown import conversion history'; END IF; END $$")
    op.drop_constraint('ck_note_import_receipt','research_note_import_receipts',type_='check')
    op.create_check_constraint('ck_note_import_receipt','research_note_import_receipts',OLD)
    op.drop_column('research_note_import_receipts','conversion_manifest');op.drop_column('research_note_import_receipts','converted_sha256')
