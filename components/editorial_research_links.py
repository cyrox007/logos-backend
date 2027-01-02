"""Private links; authorize both sides without editing/publishing targets."""
from uuid import uuid4
from sqlalchemy import Integer,Uuid,column,table,select,insert,update,delete,func,case,and_,text
from sqlalchemy.dialects.postgresql import JSONB
from components.editorial_research import RESEARCH,_current,_uid,ResearchNotFound,ResearchConflict,PAGE
from components.editorial_notes import NOTES
from components.editorial_reading_context import WORKS
from components.editorial_drafts import _PUBLICATIONS,_REVISIONS
from components.auth.editor_permissions import CapabilityContext,PERMISSIONS,EditorPermissionDenied

MAX_LINKS=100
ROLES={'work':('primary','reference','part'),'publication':('candidate','primary','part','reference'),
       'note':('reference','evidence','question'),'research':('related','continues','supports','contrasts')}
TARGET_COLUMNS={'work':'work_id','publication':'publication_id','note':'note_id','research':'related_research_id'}
LINKS=table('research_links',column('id',Uuid),column('research_id',Uuid),
            *(column(k,Uuid) for k in TARGET_COLUMNS.values()),column('kind'),column('role'),column('position',Integer),column('locator'),column('created_by',Uuid))
STATE=table('researches',column('id',Uuid),column('owner_uid',Uuid),column('links_version',Integer))
EVENTS=table('research_link_events',column('research_id',Uuid),column('version',Integer),column('actor_uid',Uuid),column('operation'),column('link',JSONB))


def _context(db,owner):
    # The outer guard already locks and validates this grant. Reuse its policy
    # for publication access; all private notes/research remain owner-only.
    role=db.scalar(text('SELECT editor_role FROM editor_grants WHERE user_uid=:uid AND NOT blocked'),{'uid':owner})
    if role not in PERMISSIONS or 'read' not in PERMISSIONS[role]:raise EditorPermissionDenied()
    return CapabilityContext(owner,role)


def _targets(db,owner,kind,research_id):
    if kind=='work':return select(WORKS.c.id,WORKS.c.title.label('label')),WORKS.c.id
    if kind=='note':
        label=case((NOTES.c.title=='','Без названия'),else_=NOTES.c.title).label('label')
        return select(NOTES.c.id,label).where(NOTES.c.owner_uid==owner,NOTES.c.status!='trashed'),NOTES.c.id
    if kind=='research':
        label=case((RESEARCH.c.title=='',func.left(func.ltrim(RESEARCH.c.initial_intent),120)),else_=RESEARCH.c.title).label('label')
        return select(RESEARCH.c.id,label).where(RESEARCH.c.owner_uid==owner,RESEARCH.c.id!=research_id),RESEARCH.c.id
    if kind=='publication':
        ctx=_context(db,owner);pub,rev=_PUBLICATIONS.c,_REVISIONS.c
        source=_PUBLICATIONS.outerjoin(_REVISIONS,and_(pub.draft_version>0,rev.publication_id==pub.id,rev.version==pub.draft_version))
        label=case((pub.draft_version>0,rev.title),else_=pub.title)
        q=select(pub.id,label.label('label')).select_from(source).where(label.is_not(None))
        if ctx.own_only:q=q.where(pub.owner_uid==owner)
        return q,pub.id
    raise ValueError()


def _target(db,owner,kind,uid,rid):
    query,column=_targets(db,owner,kind,rid)
    row=db.execute(query.where(column==uid)).mappings().one_or_none()
    if row is None:raise ResearchNotFound()
    return row


def _entry(row,label):
    return {'id':str(row['id']),'kind':row['kind'],'target_id':str(row[TARGET_COLUMNS[row['kind']]]),'label':label,
            'role':row['role'],'position':row['position'],'locator':row['locator']}


def options(db,owner,raw,params):
    if set(params)-{'kind','before'} or params.get('kind') not in ROLES:raise ValueError()
    research=_current(db,owner,raw);q,column=_targets(db,owner,params['kind'],research['id'])
    if 'before' in params:q=q.where(column>_uid(params['before']))
    rows=db.execute(q.order_by(column).limit(PAGE+1)).mappings().all()
    items=[{'id':str(r['id']),'label':r['label']} for r in rows[:PAGE]]
    return {'items':items,'before':items[-1]['id'] if len(rows)>PAGE else None}


def _version(db,owner,rid):
    return db.scalar(select(STATE.c.links_version).where(STATE.c.id==rid,STATE.c.owner_uid==owner))


def read(db,owner,raw):
    research=_current(db,owner,raw,lock=True);rid=research['id']
    rows=db.execute(select(LINKS).where(LINKS.c.research_id==rid).order_by(LINKS.c.position,LINKS.c.id).limit(MAX_LINKS+1)).mappings().all()
    if len(rows)>MAX_LINKS:raise ResearchConflict()
    # Batch label queries per kind and filter by *current* target ACL before
    # serializing any link. No title/locator/target ID of inaccessible items.
    labels={}
    for kind,column in TARGET_COLUMNS.items():
        ids=[r[column] for r in rows if r['kind']==kind]
        if ids:
            q,key=_targets(db,owner,kind,rid)
            labels[kind]={r['id']:r['label'] for r in db.execute(q.where(key.in_(ids))).mappings()}
    items=[_entry(r,labels[r['kind']][r[TARGET_COLUMNS[r['kind']]]]) for r in rows if r[TARGET_COLUMNS[r['kind']]] in labels.get(r['kind'],{})]
    version=_version(db,owner,rid);last=None
    if version:
        event=db.execute(select(EVENTS.c.operation,EVENTS.c.link).where(EVENTS.c.research_id==rid,EVENTS.c.version==version)).mappings().one()
        link=event['link']
        try:_target(db,owner,link['kind'],_uid(link['target_id']),rid)
        except ResearchNotFound:pass
        else:last={'operation':event['operation'],'link_id':link['id'],'version':version}
    # The last event is returned only when its target remains accessible. A
    # client can safely confirm an unlink after a lost response: absence alone
    # is not proof, e.g. after another mutation or target access revocation.
    return {'research_id':str(rid),'version':version,'items':items,'last_change':last}


def change(db,owner,raw,payload):
    if not isinstance(payload,dict) or type(payload.get('expected_version')) is not int or payload['expected_version']<0:raise ValueError()
    research=_current(db,owner,raw,lock=True);rid=research['id'];version=_version(db,owner,rid)
    if research['status']=='archived' or version!=payload['expected_version']:raise ResearchConflict()
    operation=payload.get('operation')
    if operation=='link' and set(payload)=={'operation','expected_version','kind','target_id','role','position','locator'}:
        kind=payload['kind'];role=payload['role'];position=payload['position'];locator=payload['locator']
        if not isinstance(kind,str) or kind not in ROLES or role not in ROLES[kind] or type(position) is not int or not 0<=position<=10000 or not isinstance(locator,str) or len(locator)>1000 or '\0' in locator or any(0xD800<=ord(c)<=0xDFFF for c in locator):raise ValueError()
        uid=_uid(payload['target_id']);target=_target(db,owner,kind,uid,rid);col=TARGET_COLUMNS[kind]
        current=db.execute(select(LINKS).where(LINKS.c.research_id==rid,LINKS.c[col]==uid)).mappings().one_or_none()
        if current:
            if (current['role'],current['position'],current['locator'])!=(role,position,locator):raise ResearchConflict()
            return read(db,owner,raw)
        if db.scalar(select(func.count()).select_from(LINKS).where(LINKS.c.research_id==rid))>=MAX_LINKS:raise ResearchConflict()
        values={k:None for k in TARGET_COLUMNS.values()};values[col]=uid
        row=db.execute(insert(LINKS).values(id=uuid4(),research_id=rid,kind=kind,role=role,position=position,locator=locator,created_by=owner,**values).returning(*LINKS.c)).mappings().one()
        entry=_entry(row,target['label'])
    elif operation=='unlink' and set(payload)=={'operation','expected_version','link_id'}:
        row=db.execute(select(LINKS).where(LINKS.c.research_id==rid,LINKS.c.id==_uid(payload['link_id']))).mappings().one_or_none()
        if row is None:raise ResearchNotFound()
        target=_target(db,owner,row['kind'],row[TARGET_COLUMNS[row['kind']]],rid);entry=_entry(row,target['label'])
        db.execute(delete(LINKS).where(LINKS.c.research_id==rid,LINKS.c.id==row['id']))
    else:raise ValueError()
    # No target title/text is copied even to history; store only link identity,
    # user's private locator/role/position. No public model is modified.
    entry.pop('label')
    db.execute(update(STATE).where(STATE.c.id==rid,STATE.c.owner_uid==owner).values(links_version=version+1))
    db.execute(insert(EVENTS).values(research_id=rid,version=version+1,actor_uid=owner,operation=operation,link=entry))
    return read(db,owner,raw)
