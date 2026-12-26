"""Bounded public search, never indexes working revisions."""
from datetime import date
from sqlalchemy import func, literal_column, Text

RUSSIAN = literal_column("'russian'::regconfig")

def plain_content(col):
    return func.regexp_replace(func.coalesce(col, literal_column("''")),
        literal_column("'<[^>]*>'"), literal_column("' '"), literal_column("'g'"))

def metadata_content(col):
    # Only public attribution names, keywords and abstract; exclude registry IDs,
    # biography and unpublished revision content.
    return func.coalesce(col.op("->>")(literal_column("'keywords'")), literal_column("''")).op("||")(literal_column("' '")).op("||")(
        func.coalesce(func.jsonb_path_query_array(col, literal_column("'$.authors[*].name'::jsonpath")).cast(Text), literal_column("''"))
    ).op("||")(literal_column("' '")).op("||")(func.coalesce(col.op("->>")(literal_column("'abstract'")), literal_column("''")))

def search_text(publication):
    col = publication.c
    return func.coalesce(col.title, literal_column("''")).op("||")(literal_column("' '")).op("||")(
        plain_content(col.content)).op("||")(literal_column("' '")).op("||")(metadata_content(col.editorial_metadata))

def search_vector(publication):
    return func.to_tsvector(RUSSIAN, search_text(publication))

def search_query(query):
    return func.websearch_to_tsquery(RUSSIAN, query)

def search_conditions(publication, query, date_from, date_to):
    col = publication.c
    conditions = []
    if len(query) > 160 or len(query.split()) > 12:
        raise ValueError('Invalid search query')
    if query:
        conditions.append(search_vector(publication).op('@@')(search_query(query)))
    start = date.fromisoformat(date_from) if date_from else None
    end = date.fromisoformat(date_to) if date_to else None
    if start and end and start > end:
        raise ValueError('Invalid date range')
    if start:
        conditions.append(func.date(col.published_at) >= start)
    if end:
        conditions.append(func.date(col.published_at) <= end)
    return conditions
