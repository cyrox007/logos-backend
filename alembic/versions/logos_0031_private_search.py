"""Current-only private FTS expression indexes, no copied document or history."""
from alembic import op

revision='logos_0031_private_search'
down_revision='logos_0030_change_proposals'
branch_labels=None
depends_on=None

INDEXES = (
    ('ix_private_fts_research', "CREATE INDEX ix_private_fts_research ON researches USING gin (to_tsvector('pg_catalog.russian'::regconfig, coalesce(title,'') || ' ' || coalesce(initial_intent,'') || ' ' || coalesce(subject,'') || ' ' || coalesce(motivation,'') || ' ' || coalesce(overview,'') || ' ' || coalesce(next_action,'') || ' ' || coalesce(readiness,'')))"),
    ('ix_private_fts_note', "CREATE INDEX ix_private_fts_note ON author_notes USING gin (to_tsvector('pg_catalog.russian'::regconfig, coalesce(title,'') || ' ' || coalesce(provenance_detail,'') || ' ' || CASE WHEN content_format='html' THEN regexp_replace(content, '<[^>]*>|&[a-zA-Z0-9#]+;', ' ', 'g') ELSE content END))"),
    ('ix_private_fts_source', "CREATE INDEX ix_private_fts_source ON editorial_sources USING gin (to_tsvector('pg_catalog.russian'::regconfig, coalesce(description,'') || ' ' || coalesce(archive_reference,'') || ' ' || coalesce(work_title,'') || ' ' || coalesce(edition,''))) WHERE scope='research_private'"),
    ('ix_private_fts_source_details', "CREATE INDEX ix_private_fts_source_details ON research_source_details USING gin (to_tsvector('pg_catalog.russian'::regconfig, coalesce(provenance,'') || ' ' || coalesce(access_note,'')))"),
    ('ix_private_fts_witness', "CREATE INDEX ix_private_fts_witness ON research_source_uses USING gin (to_tsvector('pg_catalog.russian'::regconfig, coalesce(source_snapshot ->> 'description','') || ' ' || coalesce(verification_note,'') || ' ' || coalesce(locator ->> 'book','') || ' ' || coalesce(locator ->> 'chapter','') || ' ' || coalesce(locator ->> 'verse_start','') || ' ' || coalesce(locator ->> 'verse_end','') || ' ' || coalesce(locator ->> 'translation','') || ' ' || coalesce(locator ->> 'volume','') || ' ' || coalesce(locator ->> 'page','') || ' ' || coalesce(locator ->> 'paragraph','') || ' ' || coalesce(locator ->> 'section','') || ' ' || coalesce(locator ->> 'season','') || ' ' || coalesce(locator ->> 'episode','') || ' ' || coalesce(locator ->> 'timecode','') || ' ' || coalesce(locator ->> 'quest','') || ' ' || coalesce(locator ->> 'dialogue','') || ' ' || coalesce(locator ->> 'string_id','') || ' ' || coalesce(locator ->> 'localization','') || ' ' || coalesce(locator ->> 'branch','') || ' ' || coalesce(locator ->> 'language','') || ' ' || coalesce(locator ->> 'edition','') || ' ' || coalesce(locator ->> 'url','') || ' ' || coalesce(locator ->> 'accessed_on','') || ' ' || coalesce(locator ->> 'detail','')))"),
    ('ix_private_fts_claim', "CREATE INDEX ix_private_fts_claim ON research_claims USING gin (to_tsvector('pg_catalog.russian'::regconfig, coalesce(title,'') || ' ' || coalesce(outcome,'')))"),
)

def upgrade():
    # Fail safely rather than block the 2GB server indefinitely. Rehearse on
    # a restored copy; actual maintenance timing requires explicit approval.
    op.execute("SET LOCAL lock_timeout='3s'")
    op.execute("SET LOCAL statement_timeout='60s'")
    op.execute("SET LOCAL maintenance_work_mem='32MB'")
    op.execute("SET LOCAL max_parallel_maintenance_workers=0")
    for _, sql in INDEXES:op.execute(sql)

def downgrade():
    for name, _ in reversed(INDEXES):op.drop_index(name)
