"""Personal, short-lived server-to-server editorial grants; never browser sessions."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re
import secrets
from uuid import UUID, uuid4

from sqlalchemy import text
from components.auth.editor_permissions import PERMISSIONS, require_editor_permission, EditorPermissionDenied
from components.auth.editor_sessions import resolve_editor

CLIENT = 'sites-personal'
TOKEN = re.compile(r'logos_ai_[0-9a-f]{64}')
SCOPES = {'read': frozenset({'read'}), 'drafts': frozenset({'read', 'create', 'write'})}
MAX_GRANTS = 32
MAX_ACTIVE = 3
MAX_CALLS = 300


class ExternalDenied(PermissionError):
    pass


class ExternalLimited(ValueError):
    pass


class ExternalGrantConflict(ValueError):
    pass


@dataclass(frozen=True)
class ExternalPrincipal:
    grant_id: UUID
    uid: UUID
    mode: str
    digest: str
    expires_at: object


def digest_token(token):
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ExternalDenied
    return sha256(token.encode('ascii')).hexdigest()


def _role(db, uid):
    # Same grant-row lock order as browser account/role/password operations.
    return db.scalar(text('''SELECT g.editor_role FROM editor_grants g JOIN users u ON u.uid=g.user_uid
        WHERE g.user_uid=:uid AND NOT g.blocked AND NOT u.is_deleted FOR UPDATE OF g'''), {'uid': uid})


def _check_role(role, mode):
    # First pilot deliberately only existing administrators, even though
    # external draft ownership remains narrower than browser admin access.
    if role != 'admin' or mode not in SCOPES or not SCOPES[mode] <= PERMISSIONS[role]:
        raise ExternalDenied


def _utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')


def _view(row):
    return {'id': str(row['id']), 'client': row['client'], 'request_id':str(row['request_id']),
            'mode': row['mode'], 'hours':row['requested_hours'],
            'created_at': _utc(row['created_at']), 'expires_at': _utc(row['expires_at']),
            'revoked': row['revoked_at'] is not None, 'expired': row['expired'],
            'calls_remaining': max(0, MAX_CALLS-row['calls'])}


def _own_rows(db, owner):
    return db.execute(text('''SELECT id,client,request_id,requested_hours,mode,created_at,expires_at,revoked_at,calls,
        expires_at <= clock_timestamp() AS expired FROM editor_external_grants
        WHERE owner_uid=:owner ORDER BY created_at DESC,id LIMIT :limit'''),
        {'owner': owner, 'limit': MAX_GRANTS+1}).mappings().all()


def _management_actor(db, browser_token):
    context = require_editor_permission(db, browser_token, 'read')
    if context.role != 'admin':
        raise EditorPermissionDenied('Недостаточно редакционных полномочий')
    return context.uid


def list_grants(db, browser_token):
    owner = _management_actor(db, browser_token)
    rows = _own_rows(db, owner)
    if resolve_editor(db, browser_token) != owner:
        raise ExternalDenied
    return {'items': [_view(r) for r in rows], 'server_time':_utc(db.scalar(text('SELECT clock_timestamp()')))}


def _issue_packet(payload):
    if not isinstance(payload,dict) or set(payload)!={'request_id','mode','hours','expires_at','confirm'} or payload['confirm'] is not True:
        raise ValueError('Требуется явное подтверждение')
    mode,hours=payload['mode'],payload['hours']
    if not isinstance(mode,str) or mode not in SCOPES or type(hours) is not int or hours not in (1,4,24):
        raise ValueError('Проверьте срок и разрешения')
    raw=payload['request_id'];raw_expiry=payload['expires_at']
    try:
        identity=UUID(raw)
        if identity.version!=4 or str(identity)!=raw or not isinstance(raw_expiry,str):raise ValueError
        expiry=datetime.fromisoformat(raw_expiry.replace('Z','+00:00'))
        if expiry.tzinfo!=timezone.utc or _utc(expiry)!=raw_expiry:raise ValueError
    except (ValueError,TypeError,AttributeError):raise ValueError('Некорректная попытка выдачи') from None
    return identity,mode,hours,expiry


def issue_grant(db, browser_token, payload):
    owner=_management_actor(db,browser_token)
    request_id,mode,hours,expiry=_issue_packet(payload)
    # Browser grant lock is already held. Identical concurrent/replayed issue
    # requests serialize by owner+fixed client+UUID. The secret never reappears.
    previous=db.execute(text('''SELECT id,client,request_id,requested_hours,mode,created_at,expires_at,revoked_at,calls,
        expires_at <= clock_timestamp() AS expired FROM editor_external_grants
        WHERE owner_uid=:owner AND client=:client AND request_id=:request FOR UPDATE'''),
        {'owner':owner,'client':CLIENT,'request':request_id}).mappings().one_or_none()
    if previous is not None:
        if (previous['mode'],previous['requested_hours'],previous['expires_at'])!=(mode,hours,expiry):
            raise ExternalGrantConflict
        if resolve_editor(db,browser_token)!=owner:raise ExternalDenied
        # At most one replay audit marker per issuance; repeated status checks
        # cannot grow audit without bound.
        if not db.scalar(text("SELECT EXISTS(SELECT 1 FROM editor_external_audit WHERE grant_id=:id AND action='grant_issue_replay')"),{'id':previous['id']}):
            audit(db,previous['id'],'grant_issue_replay')
        return {**_view(previous),'receipt':'existing'},False
    now=db.scalar(text('SELECT clock_timestamp()'))
    # Absolute UTC expiry from an authenticated list prevents revival of an
    # old exact packet even after the bounded 30-day receipt retention.
    if not now < expiry <= now+timedelta(hours=hours) or expiry < now+timedelta(hours=hours)-timedelta(minutes=5):
        raise ValueError('Срок попытки выдачи истёк; подтвердите состояние списка')
    db.execute(text("DELETE FROM editor_external_grants WHERE owner_uid=:owner AND expires_at <= clock_timestamp()-interval '30 days'"),{'owner':owner})
    rows=_own_rows(db,owner)
    if len(rows)>=MAX_GRANTS or sum(not r['expired'] and r['revoked_at'] is None for r in rows)>=MAX_ACTIVE:
        raise ExternalLimited
    identity,token=uuid4(),'logos_ai_'+secrets.token_hex(32)
    row=db.execute(text('''INSERT INTO editor_external_grants(id,owner_uid,client,request_id,requested_hours,mode,token_digest,expires_at)
        VALUES(:id,:owner,:client,:request,:hours,:mode,:digest,:expiry)
        RETURNING id,client,request_id,requested_hours,mode,created_at,expires_at,revoked_at,calls,false AS expired'''),
        {'id':identity,'owner':owner,'client':CLIENT,'request':request_id,'hours':hours,'mode':mode,'digest':digest_token(token),'expiry':expiry}).mappings().one()
    if resolve_editor(db,browser_token)!=owner or db.scalar(text('SELECT clock_timestamp()'))>=expiry:
        raise ExternalDenied
    audit(db,identity,'grant_issue')
    return {**_view(row),'receipt':'created','token':token},True


def revoke_grant(db, browser_token, identity, payload):
    owner = _management_actor(db, browser_token)
    if not isinstance(payload, dict) or payload != {'confirm': True} or payload['confirm'] is not True:
        raise ValueError('Требуется явное подтверждение')
    row = db.execute(text('''SELECT id,client,request_id,requested_hours,mode,created_at,expires_at,revoked_at,calls,
        expires_at <= clock_timestamp() AS expired FROM editor_external_grants
        WHERE id=:id AND owner_uid=:owner FOR UPDATE'''), {'id': identity,'owner': owner}).mappings().one_or_none()
    if row is None:
        raise LookupError
    if row['revoked_at'] is None:
        row = db.execute(text('''UPDATE editor_external_grants SET revoked_at=clock_timestamp()
            WHERE id=:id RETURNING id,client,request_id,requested_hours,mode,created_at,expires_at,revoked_at,calls,
            expires_at <= clock_timestamp() AS expired'''), {'id': identity}).mappings().one()
        audit(db, identity, 'grant_revoke')
    if resolve_editor(db, browser_token) != owner:
        raise ExternalDenied
    return _view(row)


def authorize(db, digest, action=None):
    # First identify without a row lock, then acquire editor grant → external grant.
    # A revoke operation takes the same locks and cannot race a commit silently.
    uid = db.scalar(text('SELECT owner_uid FROM editor_external_grants WHERE token_digest=:digest'), {'digest': digest})
    if uid is None:
        raise ExternalDenied
    role = _role(db, uid)
    row = db.execute(text('''SELECT id,owner_uid,mode,expires_at,calls FROM editor_external_grants
        WHERE token_digest=:digest AND owner_uid=:uid AND revoked_at IS NULL
        AND expires_at > clock_timestamp() FOR UPDATE'''), {'digest': digest,'uid': uid}).mappings().one_or_none()
    if row is None:
        raise ExternalDenied
    _check_role(role, row['mode'])
    if action is not None and action not in SCOPES[row['mode']]:
        raise EditorPermissionDenied('Недостаточно разрешений подключения')
    if row['calls'] >= MAX_CALLS:
        raise ExternalLimited
    return ExternalPrincipal(row['id'], uid, row['mode'], digest, row['expires_at'])


def finish(db, principal, action, publication_id=None, *, request_id=None, request_hash=None, version=None, state_version=None):
    # clock_timestamp rather than transaction start: expiration while waiting
    # for locks aborts the whole operation, including the draft/audit changes.
    if authorize(db, principal.digest).grant_id != principal.grant_id:
        raise ExternalDenied
    audit(db, principal.grant_id, action, publication_id, request_id=request_id,
          request_hash=request_hash, version=version, state_version=state_version)
    db.execute(text('UPDATE editor_external_grants SET calls=calls+1 WHERE id=:id'), {'id': principal.grant_id})


def audit(db, grant_id, action, publication_id=None, *, request_id=None, request_hash=None, version=None, state_version=None):
    db.execute(text('''INSERT INTO editor_external_audit(grant_id,action,publication_id,request_id,request_hash,version,state_version)
        VALUES(:grant,:action,:publication,:request,:hash,:version,:state)'''),
        {'grant': grant_id,'action': action,'publication': publication_id,'request': request_id,
         'hash': request_hash,'version': version,'state': state_version})
