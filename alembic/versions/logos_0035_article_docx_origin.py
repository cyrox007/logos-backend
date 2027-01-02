"""M13.5.4: exact private DOCX original for an explicitly staged L07 article."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='logos_0035_article_docx_origin'
down_revision='logos_0034_article_import_origin'
branch_labels=None
depends_on=None

COMMON="""provider IN ('local','google_docs_export') AND length(document_key)>0 AND length(tab_key)>0
    AND length(logical_role)>0 AND length(source_revision)>0 AND target_version=1
    AND octet_length(original)=original_size AND source_sha256 ~ '^[0-9a-f]{64}$' AND canonical_sha256 ~ '^[0-9a-f]{64}$'
    AND request_hash ~ '^[0-9a-f]{64}$' AND jsonb_typeof(image_manifest)='array'
    AND jsonb_array_length(image_manifest)<=48"""
TEXT="""((source_format IN ('text','html') AND policy_version=1 AND conversion_manifest IS NULL) OR
    (source_format='markdown' AND policy_version=2 AND conversion_manifest IS NOT NULL AND jsonb_typeof(conversion_manifest)='object'
    AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256'=canonical_sha256))"""
OLD=COMMON+' AND original_size BETWEEN 1 AND 524288 AND '+TEXT
NEW=COMMON+""" AND ((original_size BETWEEN 1 AND 524288 AND """+TEXT+""")
    OR (source_format='docx' AND policy_version=3 AND original_size BETWEEN 1 AND 8388608
        AND conversion_manifest IS NOT NULL AND jsonb_typeof(conversion_manifest)='object'
        AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256'=canonical_sha256
        AND conversion_manifest->>'conversion_sha256' IS NOT NULL AND conversion_manifest->>'conversion_sha256' ~ '^[0-9a-f]{64}$'
        AND conversion_manifest->'manifest' IS NOT NULL AND jsonb_typeof(conversion_manifest->'manifest')='object'))"""


def upgrade():
    op.create_table('editor_article_import_docx',
        sa.Column('import_id',sa.Uuid(),sa.ForeignKey('editor_article_imports.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('source_sha256',sa.String(64),nullable=False),
        sa.Column('original_size',sa.Integer(),nullable=False),
        sa.Column('original',sa.LargeBinary(),nullable=False),
        sa.Column('conversion_manifest',JSONB(),nullable=False),
        sa.CheckConstraint("""original_size BETWEEN 1 AND 8388608 AND octet_length(original)=original_size
          AND source_sha256 ~ '^[0-9a-f]{64}$' AND jsonb_typeof(conversion_manifest)='object'
          AND conversion_manifest->>'sha256' IS NOT NULL AND conversion_manifest->>'sha256' ~ '^[0-9a-f]{64}$'
          AND conversion_manifest->>'conversion_sha256' IS NOT NULL AND conversion_manifest->>'conversion_sha256' ~ '^[0-9a-f]{64}$'
          AND conversion_manifest->'manifest' IS NOT NULL AND jsonb_typeof(conversion_manifest->'manifest')='object'""",name='ck_article_import_docx'))
    op.drop_constraint('ck_article_import_origin','research_article_import_origins',type_='check')
    op.create_check_constraint('ck_article_import_origin','research_article_import_origins',NEW)


def downgrade():
    op.execute('LOCK TABLE editor_article_imports, editor_article_import_docx, research_article_import_origins IN ACCESS EXCLUSIVE MODE')
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT 1 FROM research_article_import_origins WHERE source_format='docx')
        OR EXISTS(SELECT 1 FROM editor_article_import_docx)
        OR EXISTS(SELECT 1 FROM editor_article_imports WHERE NOT completed AND payload->'origin'->>'format'='docx')
        THEN RAISE EXCEPTION 'Cannot remove private DOCX originals or pending imports'; END IF; END $$""")
    op.drop_constraint('ck_article_import_origin','research_article_import_origins',type_='check')
    op.create_check_constraint('ck_article_import_origin','research_article_import_origins',OLD)
    op.drop_table('editor_article_import_docx')
