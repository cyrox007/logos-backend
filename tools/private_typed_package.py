"""Offline structural validation only for explicitly selected typed private TXT units."""
from urllib.parse import urlsplit
from components import editorial_research as research,editorial_methodology as methodology,editorial_sources_private as evidence
from components.editorial_research_import import META,METHOD_META,SOURCE_FIELDS,SOURCE_ORIGINAL_FIELDS,MAX_BYTES

TYPED_TARGETS=('research','methodology','source')


def require(condition):
    if not condition:raise ValueError()


def validate_typed_text(target,title,raw,metadata):
    # No DB connection or inferred relationships. Reference UUID syntax is
    # checked here; actual existence, permission, and historical version are
    # rechecked by the genuine typed API before preview/commit.
    require(target in TYPED_TARGETS and isinstance(raw,str) and raw.strip() and '\0' not in raw and not any(0xd800<=ord(c)<=0xdfff for c in raw) and isinstance(metadata,dict))
    if target=='research':
        require(len(raw)<=research.TEXT_LIMITS['initial_intent'] and len(raw.encode())<=MAX_BYTES and set(metadata)==META and metadata['title']==title)
        if metadata['type_id'] is not None: research._uid(metadata['type_id'])
        research._validate(None,{**metadata,'type_id':None,'initial_intent':raw,'subject':'','motivation':'','overview':'','next_action':'','readiness':''},initial=True)
    elif target=='methodology':
        require(len(raw.encode())<=32768 and set(metadata)==METHOD_META and metadata['title']==title)
        did=metadata['direction_id'];version=metadata['direction_version']
        if did is None: require(version is None)
        else:
            research._uid(did);require(type(version) is int and 1<=version<=2147483647)
        # Empty pin in this pure shape validation is deliberate, not proof
        # that the explicitly declared real pin is valid in a specific DB.
        methodology._validate(None,None,'methodology',{**metadata,'direction_id':None,'direction_version':None,'body':raw})
    else:
        require(len(raw.encode())<=32768)
        field=metadata.get('original_field');require(field in SOURCE_ORIGINAL_FIELDS)
        expected=SOURCE_FIELDS|{'original_field'} if field=='receipt-only' else (SOURCE_FIELDS-{field})|{'original_field'}
        require(set(metadata)==expected)
        fields={k:v for k,v in metadata.items() if k!='original_field'}
        if field!='receipt-only':fields[field]=raw
        canonical,details=evidence._source_values(fields)
        require(field=='receipt-only' or (canonical|details)[field]==raw)
        require(not canonical['url'] or '@' not in urlsplit(canonical['url']).netloc)
    return raw
