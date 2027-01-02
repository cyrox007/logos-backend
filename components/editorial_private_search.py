"""Owner-only current-revision search. Never used by public search or AI retrieval."""
from sqlalchemy import text

# These exact expressions match migration 0031. Only constant, repository-owned
# identifiers are substituted into SQL. All query text and owner IDs are bindings.
CONFIG = "'pg_catalog.russian'::regconfig"
PAGE = 20
MAX_OFFSET = 400
KINDS = ('research', 'note', 'source', 'witness', 'claim')
SCOPES = ('active', 'archived', 'trashed', 'all')


def words(alias, fields):
    return " || ' ' || ".join(f"coalesce({alias}.{field},'')" for field in fields)


def vector(expression):
    return f"to_tsvector({CONFIG}, {expression})"


def note_text(alias):
    # Only current, previously validated note HTML; tags/attributes never enter
    # the index. Common HTML entities become separators, not encoded tokens.
    html = f"regexp_replace({alias}.content, '<[^>]*>|&[a-zA-Z0-9#]+;', ' ', 'g')"
    return f"{words(alias, ('title','provenance_detail'))} || ' ' || CASE WHEN {alias}.content_format='html' THEN {html} ELSE {alias}.content END"


def witness_text(alias):
    fields = ('book','chapter','verse_start','verse_end','translation','volume','page','paragraph','section','season','episode','timecode','quest','dialogue','string_id','localization','branch','language','edition','url','accessed_on','detail')
    locators = " || ' ' || ".join(f"coalesce({alias}.locator ->> '{key}','')" for key in fields)
    return f"coalesce({alias}.source_snapshot ->> 'description','') || ' ' || coalesce({alias}.verification_note,'') || ' ' || {locators}"


def expressions():
    return {
        'research': words('r', ('title','initial_intent','subject','motivation','overview','next_action','readiness')),
        'note': note_text('n'),
        'source': words('s', ('description','archive_reference','work_title','edition')),
        'source_details': words('d', ('provenance','access_note')),
        'witness': witness_text('w'),
        'claim': words('c', ('title','outcome')),
    }


def _branch(kind):
    e=expressions()
    if kind=='research':
        source='researches r'; ident='r.id'; parent='r.id'; label="coalesce(nullif(r.title,''),left(ltrim(r.initial_intent),120))"; state='r.status'; acl='r.owner_uid=:owner'; version='r.version'
    elif kind=='note':
        source='author_notes n'; ident='n.id'; parent='NULL::uuid'; label="coalesce(nullif(n.title,''),'Заметка без названия')"; state='n.status'; acl='n.owner_uid=:owner'; version='n.version'
    elif kind=='source':
        source='editorial_sources s JOIN research_source_details d ON d.source_id=s.id'; ident='s.id'; parent='NULL::uuid'; label='s.description'; state="'active'::text"; acl="s.scope='research_private' AND s.owner_uid=:owner"; version='s.version'
    elif kind=='witness':
        source='research_source_uses w JOIN researches r ON r.id=w.research_id'; ident='w.id'; parent='r.id'; label="coalesce(w.source_snapshot ->> 'description','Свидетельство')"; state='r.status'; acl='r.owner_uid=:owner'; version='w.version'
    elif kind=='claim':
        source='research_claims c JOIN researches r ON r.id=c.research_id'; ident='c.id'; parent='r.id'; label='c.title'; state="CASE WHEN r.status='archived' OR c.state='archived' THEN 'archived' ELSE c.state END"; acl='r.owner_uid=:owner'; version='c.version'
    else: raise ValueError()
    content=e[kind]; v=vector(content)
    condition=f'{v} @@ query.q'
    if kind=='source':
        # Private details have their own expression GIN. Keep field-group match
        # explicit rather than scanning shared source data or copying text.
        dv=vector(e['source_details']);condition=f'({condition} OR {dv} @@ query.q)'; v=f'({v} || {dv})';content=f"{content} || ' ' || {e['source_details']}"
        # The indexed field groups can each satisfy the AND query.
    states=f"(:scope='all' AND ({state})<>'trashed' OR :scope='active' AND ({state}) NOT IN ('archived','trashed') OR :scope='archived' AND ({state})='archived' OR :scope='trashed' AND ({state})='trashed')"
    return f"SELECT '{kind}'::text AS kind,{ident} AS id,{parent} AS research_id,left({label},1000) AS label,({state})::text AS state,{version} AS version,{content} AS content,{v} AS vector FROM {source} CROSS JOIN query WHERE {acl} AND ({states}) AND ({condition})"


def search(db, owner, payload):
    if not isinstance(payload,dict) or set(payload)!={'query','kind','scope','sort','offset'}:raise ValueError()
    q=payload['query'];kind=payload['kind'];scope=payload['scope'];sort=payload['sort'];offset=payload['offset']
    if not isinstance(q,str) or not q.strip() or len(q)>160 or len(q.split())>12 or any(ord(x)<32 or 0xd800<=ord(x)<=0xdfff for x in q):raise ValueError()
    if kind not in ('all',*KINDS) or scope not in SCOPES or sort not in ('relevance','title') or type(offset) is not int or not 0<=offset<=MAX_OFFSET or offset%PAGE:raise ValueError()
    db.execute(text("SET LOCAL statement_timeout='1500ms'"))
    branches=' UNION ALL '.join(_branch(k) for k in (KINDS if kind=='all' else (kind,)))
    # Materialized matched rows contain ONLY actor-owned, currently eligible
    # records. Ranking and snippets cannot evaluate on a foreign match. No total.
    order='rank DESC,kind,id' if sort=='relevance' else 'lower(label),kind,id'
    statement=f"""WITH query AS MATERIALIZED (SELECT plainto_tsquery({CONFIG},:q) AS q),
    matched AS MATERIALIZED ({branches}),
    page AS MATERIALIZED (SELECT matched.*,ts_rank_cd(vector,query.q,32) AS rank FROM matched CROSS JOIN query
        WHERE numnode(query.q)>0 ORDER BY {order} LIMIT :limit OFFSET :offset)
    SELECT kind,id,research_id,label,state,version,left(ts_headline({CONFIG},content,query.q,
       'StartSel=[[, StopSel=]], MaxFragments=2, MaxWords=24, MinWords=8, FragmentDelimiter= … '),700) AS snippet
       FROM page CROSS JOIN query ORDER BY {order}"""
    rows=db.execute(text(statement),{'owner':owner,'q':q.strip(),'scope':scope,'limit':PAGE+1,'offset':offset}).mappings().all()
    return {'items':[{**dict(r),'id':str(r['id']),'research_id':str(r['research_id']) if r['research_id'] else None} for r in rows[:PAGE]],
            'next_offset':offset+PAGE if len(rows)>PAGE and offset<MAX_OFFSET else None,
            'limited':len(rows)>PAGE and offset==MAX_OFFSET}
