"""Explicit review and due jobs; publication remains the existing transaction."""
from datetime import datetime, timedelta, timezone
from uuid import UUID
from sqlalchemy import Boolean, DateTime, Integer, String, Text, Uuid, column, func, insert, select, table, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError
from components.auth.editor_permissions import PERMISSIONS, EditorPermissionDenied, require_editor_permission
from components.editorial_drafts import _read, _draft_image_ids, DraftNotFound, PrivateDraftImages, DraftImageInvalid

WORKFLOW = table('publication_editorial_workflow', column('publication_id', Uuid),
    column('draft_version',Integer),column('state_version',Integer),column('workflow_version',Integer),column('status',String),
    column('submitted_by',Uuid),column('approved_by',Uuid),column('scheduled_by',Uuid),column('scheduled_at',DateTime(timezone=True)),
    column('include_images',Boolean),column('note',Text),column('updated_at',DateTime(timezone=True)))
EVENTS = table('publication_editorial_workflow_events',column('id',Integer),column('publication_id',Uuid),
    column('workflow_version',Integer),column('draft_version',Integer),column('state_version',Integer),column('status',String),
    column('action',String),column('actor_uid',Uuid),column('actor_kind',String),column('actor_label',String),column('scheduled_at',DateTime(timezone=True)),
    column('include_images',Boolean),column('note',Text),column('created_at',DateTime(timezone=True)))
ACTIVE = {'submitted','approved','scheduled'}
READABILITY_ACTION = 'readability_ack_v1'
MAX_VERSION = 2_147_483_647

class WorkflowConflict(ValueError):
    """The workflow changed or its exact draft/state is no longer approved."""

def workflow_required(session):
    from components.site_settings import get_setting
    return get_setting(session, 'editorial_review_required') is True


def _get(db,pid):
    return db.execute(select(WORKFLOW).where(WORKFLOW.c.publication_id==pid)).mappings().one_or_none()

def _matches(row,current):
    return row is not None and (row['draft_version'],row['state_version'])==(current.version,current.state_version)

def _status(row,current):
    if row is None:return 'none'
    if row['status'] in ACTIVE and not _matches(row,current):return 'stale'
    return row['status']

def _permission(db,uid,permission):
    # Previous explicit schedule is the mandate, not a fabricated session.
    # NOWAIT avoids inversion with operator waiting on a publication lock.
    try:
        with db.begin_nested():
            role=db.scalar(text("SELECT g.editor_role FROM editor_grants g JOIN users u ON u.uid=g.user_uid WHERE g.user_uid=:uid AND NOT g.blocked AND NOT u.is_deleted FOR UPDATE OF g,u NOWAIT"),{'uid':uid})
    except DBAPIError as exc:
        if (getattr(exc.orig,'pgcode',None) or getattr(exc.orig,'sqlstate',None))=='55P03':
            raise WorkflowConflict('Редакционный допуск изменяется. Повторите проверку позже.') from exc
        raise
    if role not in PERMISSIONS or permission not in PERMISSIONS[role]:
        raise EditorPermissionDenied('Редакционные полномочия отозваны')

def _write(db,pid,current,row,action,status,actor,*,kind='editor',**updates):
    version=1 if row is None else row['workflow_version']+1
    if version>MAX_VERSION:raise WorkflowConflict('Превышено число редакционных решений')
    values={k:row[k] if row is not None else (False if k=='include_images' else '' if k=='note' else None)
        for k in ('submitted_by','approved_by','scheduled_by','scheduled_at','include_images','note')}
    values.update(updates)
    record=dict(publication_id=pid,draft_version=current.version,state_version=current.state_version,workflow_version=version,
        status=status,updated_at=func.statement_timestamp(),**values)
    statement=pg_insert(WORKFLOW).values(**record)
    db.execute(statement.on_conflict_do_update(index_elements=['publication_id'],set_={k:v for k,v in record.items() if k!='publication_id'}))
    actor_label='Планировщик' if actor is None else (db.scalar(text("SELECT trim(concat_ws(' ',firstname,surname)) FROM users WHERE uid=:uid"),{'uid':actor}) or str(actor))[:200]
    db.execute(insert(EVENTS).values(publication_id=pid,workflow_version=version,draft_version=current.version,
        state_version=current.state_version,action=action,status=status,actor_uid=actor,actor_label=actor_label,actor_kind=kind,
        scheduled_at=values['scheduled_at'],include_images=values['include_images'],note=values['note']))
    return _get(db,pid)

def record_readability(db,current,row,actor,reason,*,status=None):
    """Private, server-generated event. A normal workflow note never counts."""
    from components.editorial_readability import review_reason
    reason=review_reason(reason)
    if not reason:raise ValueError('Укажите основание проверки читабельности')
    previous=row if row is not None else _get(db,current.publication_id)
    same=_matches(previous,current)
    updates={} if same else dict(submitted_by=None,approved_by=None,scheduled_by=None,scheduled_at=None,include_images=False)
    return _write(db,current.publication_id,current,previous,READABILITY_ACTION,status or previous['status'],actor,note=reason,**updates)


def reviewed_readability(db,current,row):
    """Only a server ack immediately followed by this exact live approval.

    A scheduled row must also retain the exact next schedule event. The caller
    holds publication row lock; reviewer/scheduler permissions are revalidated
    before publication independently of this proof.
    """
    if not _matches(row,current) or row['status'] not in {'approved','scheduled'} or row['approved_by'] is None:return False
    approved_version=row['workflow_version']-(1 if row['status']=='scheduled' else 0)
    versions={approved_version-1,approved_version}
    if row['status']=='scheduled':versions.add(row['workflow_version'])
    events={e['workflow_version']:e for e in db.execute(select(EVENTS).where(EVENTS.c.publication_id==current.publication_id,EVENTS.c.workflow_version.in_(versions))).mappings()}
    def exact(event,action,actor):
        return bool(event and event['action']==action and event['actor_kind']=='editor' and event['actor_uid']==actor and (event['draft_version'],event['state_version'])==(current.version,current.state_version))
    ack=events.get(approved_version-1);approved=events.get(approved_version)
    if not exact(ack,READABILITY_ACTION,row['approved_by']) or not ack['note'].strip() or not exact(approved,'approve',row['approved_by']):return False
    return row['status']!='scheduled' or exact(events.get(row['workflow_version']),'schedule',row['scheduled_by'])


def _json_value(row,key):
    val=row[key]
    return str(val) if isinstance(val,UUID) else val.isoformat() if isinstance(val,datetime) else val

def _view(db,current,row):
    result=dict(publication_id=str(current.publication_id),draft_version=current.version,state_version=current.state_version,
        workflow_version=row['workflow_version'] if row else 0,status=_status(row,current),required=workflow_required(db),
        reviewed_version=row['draft_version'] if row else None,reviewed_state_version=row['state_version'] if row else None,
        include_images=bool(row and row['include_images']),readability_reviewed=reviewed_readability(db,current,row),scheduled_at=_json_value(row,'scheduled_at') if row else None,
        submitted_by=_json_value(row,'submitted_by') if row else None,approved_by=_json_value(row,'approved_by') if row else None,
        scheduled_by=_json_value(row,'scheduled_by') if row else None,note=row['note'] if row else '')
    events=db.execute(select(EVENTS).where(EVENTS.c.publication_id==current.publication_id).order_by(EVENTS.c.id.desc()).limit(30)).mappings().all()
    result['history']=[{k:_json_value(event,k) for k in ('workflow_version','draft_version','state_version','status','action','actor_uid',
        'actor_kind','actor_label','scheduled_at','include_images','note','created_at')} for event in events]
    return result

def read_workflow(db,pid,token):
    require_editor_permission(db,token,'read',pid)
    current=_read(db,pid,lock=False)
    return _view(db,current,_get(db,pid))

def _requires_media_confirmation(db,current):
    return bool(_draft_image_ids(current.content) or current.cover_asset_id)

def _date(value,now):
    if not isinstance(value,str) or len(value)>40:raise ValueError('Укажите дату в UTC')
    try:stamp=datetime.fromisoformat(value)
    except ValueError:raise ValueError('Укажите дату в UTC') from None
    if stamp.tzinfo!=timezone.utc or not now<stamp<=now+timedelta(days=365):
        raise ValueError('Дата UTC должна быть будущей, не далее года')
    return stamp

def change_workflow(db,pid,token,*,operation,expected_version,expected_state_version,expected_workflow_version,note='',scheduled_at=None,include_images=False,readability_reason=None):
    from components.editorial_readability import analyze_draft, ReadabilityReviewRequired, review_reason
    reason=review_reason(readability_reason)
    if readability_reason is not None and operation!='approve':raise ValueError('Основание читабельности относится только к утверждению')
    actions={'submit':'write','withdraw':'write','approve':'review','reject':'review','schedule':'publish'}
    if not isinstance(operation,str) or operation not in actions or type(include_images) is not bool or not isinstance(note,str) or len(note)>1000:
        raise ValueError('Некорректное решение')
    context=require_editor_permission(db,token,actions[operation],pid)
    current=_read(db,pid,lock=True)
    require_editor_permission(db,token,actions[operation],pid)
    row=_get(db,pid);version=row['workflow_version'] if row else 0
    if any(type(x) is not int for x in (expected_version,expected_state_version,expected_workflow_version)) or (expected_version,expected_state_version,expected_workflow_version)!=(current.version,current.state_version,version):
        raise WorkflowConflict('Редакционная версия или решение изменились')
    state=_status(row,current);note=note.strip()
    if current.status=='archived' and operation!='withdraw':raise ValueError('Материал в архиве')
    if operation=='submit':
        if state in ACTIVE or not current.title.strip() or not current.content.strip() or (current.status=='published' and current.published_version==current.version):
            raise ValueError('Нет новой сохранённой редакции для проверки')
        row=_write(db,pid,current,row,'submit','submitted',context.uid,submitted_by=context.uid,approved_by=None,
            scheduled_by=None,scheduled_at=None,include_images=False,note=note)
    elif operation in ('approve','reject'):
        if state!='submitted':raise WorkflowConflict('Нужно представить актуальную редакцию на проверку')
        if operation=='approve' and _requires_media_confirmation(db,current) and not include_images:
            raise PrivateDraftImages('Подтвердите копии иллюстраций проверенной редакции')
        if operation=='reject' and not note:raise ValueError('Укажите причину отклонения')
        if operation=='approve':
            report,_=analyze_draft(db,current)
            if report['requires_review'] and not reason:raise ReadabilityReviewRequired(report)
            if report['requires_review']:row=record_readability(db,current,row,context.uid,reason)
        row=_write(db,pid,current,row,operation,'approved' if operation=='approve' else 'rejected',context.uid,
            approved_by=context.uid if operation=='approve' else None,include_images=include_images if operation=='approve' else False,note=note)
    elif operation=='withdraw':
        if state not in ACTIVE|{'stale'}:raise WorkflowConflict('Нет действующего решения')
        if context.uid!=row['submitted_by'] and 'publish' not in context.permissions:
            raise EditorPermissionDenied('Можно отозвать только собственную заявку')
        row=_write(db,pid,current,row,'withdraw','withdrawn',context.uid,note=note)
    else:
        if state!='approved':raise WorkflowConflict('Нужно подтвердить актуальную редакцию')
        _permission(db,row['approved_by'],'review')
        report,_=analyze_draft(db,current)
        if report['requires_review'] and not reviewed_readability(db,current,row):raise ReadabilityReviewRequired(report)
        stamp=_date(scheduled_at,db.scalar(select(func.statement_timestamp())))
        if _requires_media_confirmation(db,current) and (not row['include_images'] or not include_images):
            raise PrivateDraftImages('Подтвердите публикацию копий иллюстраций')
        row=_write(db,pid,current,row,'schedule','scheduled',context.uid,scheduled_by=context.uid,scheduled_at=stamp,include_images=include_images,note=note)
    return _view(db,current,row)

def before_direct_publish(db,current,include_images):
    row=_get(db,current.publication_id);state=_status(row,current)
    if state=='scheduled':raise WorkflowConflict('Отзовите запланированную публикацию перед немедленной')
    if workflow_required(db):
        if state!='approved':raise WorkflowConflict('Редакция не утверждена для публикации')
        _permission(db,row['approved_by'],'review')
        if _requires_media_confirmation(db,current) and (not row['include_images'] or not include_images):
            raise PrivateDraftImages('Нужны утверждение и подтверждение иллюстраций')
    return row if row and state in ACTIVE else None

def after_direct_publish(db,current,row,actor):
    if row is not None:_write(db,current.publication_id,current,row,'publish','published',actor,note='Немедленная публикация')

def run_due_schedules(db,*,limit=20):
    """Operator-controlled bounded invocation; no daemon or HTTP route. Commit the batch after return."""
    if type(limit) is not int or not 1<=limit<=100:raise ValueError('Лимит 1–100')
    from components.editorial_drafts import _publish_locked
    from components.editorial_readability import ReadabilityReviewRequired
    due=db.execute(select(WORKFLOW.c.publication_id).where(WORKFLOW.c.status=='scheduled',
        WORKFLOW.c.scheduled_at<=func.statement_timestamp()).order_by(WORKFLOW.c.scheduled_at,WORKFLOW.c.publication_id).limit(limit)).scalars().all()
    results=[]
    for pid in due:
        locked=db.scalar(text("SELECT id FROM publications WHERE id=:pid FOR UPDATE SKIP LOCKED"),{'pid':pid})
        if locked is None:continue
        current=_read(db,pid,lock=True);row=_get(db,pid)
        if not row or row['status']!='scheduled' or row['scheduled_at']>db.scalar(select(func.statement_timestamp())):continue
        if not _matches(row,current) or current.status=='archived':
            # Audit the exact outdated approval, not the new unscheduled version.
            from dataclasses import replace
            old=replace(current,version=row['draft_version'],state_version=row['state_version'])
            _write(db,pid,old,row,'stale','stale',None,kind='scheduler',note='Редакция или состояние изменились')
            results.append((pid,'stale'));continue
        def eligible():
            _permission(db,row['approved_by'],'review');_permission(db,row['scheduled_by'],'publish')
        try:
            with db.begin_nested():
                eligible()
                _publish_locked(db,current,include_images=row['include_images'],revalidate=eligible,readability_reviewed=reviewed_readability(db,current,row))
        except WorkflowConflict:
            # Contended roles are not revoked: leave pending for next explicit invocation.
            results.append((pid,'busy'));continue
        except ReadabilityReviewRequired:
            _write(db,pid,current,row,'failed','failed',None,kind='scheduler',note='Не подтверждена читабельность точной редакции; требуется новая проверка')
            results.append((pid,'failed'));continue
        except (EditorPermissionDenied,ValueError,DraftNotFound,PrivateDraftImages,DraftImageInvalid):
            _write(db,pid,current,row,'failed','failed',None,kind='scheduler',note='Отозван допуск или не выполнены условия публикации')
            results.append((pid,'failed'));continue
        _write(db,pid,current,row,'publish','published',None,kind='scheduler',note='Выполнено утверждённое расписание')
        results.append((pid,'published'))
    return results
