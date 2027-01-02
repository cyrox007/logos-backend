"""M13.5.6: exact binary DOCX note receipt, native manifest kept off history list."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='logos_0036_note_docx_receipt'
down_revision='logos_0035_article_docx_origin'
branch_labels=None
depends_on=None

COMMON="source_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' AND octet_length(original)=original_size AND target_version>0"
TEXT="""((source_format IN ('text','html') AND policy_version=1 AND converted_sha256 IS NULL AND conversion_manifest IS NULL)
    OR (source_format='markdown' AND policy_version=2 AND converted_sha256 IS NOT NULL AND converted_sha256 ~ '^[0-9a-f]{64}$'
    AND conversion_manifest IS NOT NULL AND jsonb_typeof(conversion_manifest)='object'
    AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256'=converted_sha256))"""
OLD=COMMON+' AND original_size BETWEEN 1 AND 131072 AND '+TEXT
NEW=COMMON+""" AND ((original_size BETWEEN 1 AND 131072 AND docx_native_manifest IS NULL AND """+TEXT+""")
    OR (source_format='docx' AND policy_version=3 AND original_size BETWEEN 1 AND 8388608
        AND converted_sha256 IS NOT NULL AND converted_sha256 ~ '^[0-9a-f]{64}$'
        AND conversion_manifest IS NOT NULL AND jsonb_typeof(conversion_manifest)='object'
        AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256'=converted_sha256
        AND conversion_manifest->>'conversion_sha256' IS NOT NULL AND conversion_manifest->>'conversion_sha256' ~ '^[0-9a-f]{64}$'
        AND docx_native_manifest IS NOT NULL AND jsonb_typeof(docx_native_manifest)='object'
        AND docx_native_manifest->>'parser' IS NOT NULL AND docx_native_manifest->>'parser'='logos-offline-docx/1'
        AND docx_native_manifest->>'target' IS NOT NULL AND docx_native_manifest->>'target'='note'
        AND docx_native_manifest->'media' IS NOT NULL AND jsonb_typeof(docx_native_manifest->'media')='array'
        AND jsonb_array_length(docx_native_manifest->'media')=0
        AND docx_native_manifest->'image_refs' IS NOT NULL AND jsonb_typeof(docx_native_manifest->'image_refs')='array'
        AND jsonb_array_length(docx_native_manifest->'image_refs')=0))"""


def upgrade():
    op.add_column('research_note_import_receipts',sa.Column('docx_native_manifest',JSONB(),nullable=True))
    op.drop_constraint('ck_note_import_receipt','research_note_import_receipts',type_='check')
    op.create_check_constraint('ck_note_import_receipt','research_note_import_receipts',NEW)


def downgrade():
    op.execute('LOCK TABLE research_note_import_receipts IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_note_import_receipts WHERE source_format='docx')
        THEN RAISE EXCEPTION 'Cannot remove private DOCX note originals and native manifest'; END IF; END $$""")
    op.drop_constraint('ck_note_import_receipt','research_note_import_receipts',type_='check')
    op.create_check_constraint('ck_note_import_receipt','research_note_import_receipts',OLD)
    op.drop_column('research_note_import_receipts','docx_native_manifest')
