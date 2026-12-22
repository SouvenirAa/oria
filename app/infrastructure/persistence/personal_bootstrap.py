"""Offline signed bootstrap entry point, intentionally absent from HTTP routers."""
from datetime import datetime, timezone
import base64
import json
from uuid import uuid4
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature

from app.domain.personal_capabilities import REGISTRY_VERSION,ROLES
from app.domain.state_contracts import StateError,canonical_hash
from app.infrastructure.persistence.user_state import one


def verified_manifest(manifest,signature,public_key,now):
    required={'schema_version','manifest_id','issuer','subject','roles','expires_at'}
    if not isinstance(manifest,dict) or set(manifest)!=required or manifest['schema_version']!='personal-bootstrap-v1':
        raise StateError('BOOTSTRAP_MANIFEST_INVALID','启动授权清单无效',422)
    roles=manifest['roles']
    if not isinstance(roles,list) or not roles or len(set(roles))!=len(roles) or not set(roles)<=set(ROLES):
        raise StateError('BOOTSTRAP_MANIFEST_INVALID','启动角色无效',422)
    try:
        expires=datetime.fromisoformat(manifest['expires_at'])
        if expires.tzinfo is None or expires<=now or not all(isinstance(manifest[k],str) and 1<=len(manifest[k])<=500 for k in ('manifest_id','issuer','subject')):
            raise ValueError('expired')
        raw=json.dumps(manifest,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
        Ed25519PublicKey.from_public_bytes(public_key).verify(base64.b64decode(signature,validate=True),raw)
    except (ValueError,TypeError,InvalidSignature) as exc:
        raise StateError('BOOTSTRAP_SIGNATURE_INVALID','启动授权签名无效或已过期',403) from exc
    return expires


async def bootstrap_roles(repository,manifest,signature,public_key):
    """The caller supplies a deployment-pinned public key; no HTTP/client flag."""
    r=repository;t=r.t
    async with r.engine.begin() as c:
        now=await r.now(c);expires=verified_manifest(manifest,signature,public_key,now)
        await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':'personal-bootstrap:'+manifest['manifest_id']})
        identity=await one(c,sa.select(t['auth_identities']).where(t['auth_identities'].c.issuer==manifest['issuer'],t['auth_identities'].c.subject==manifest['subject'],t['auth_identities'].c.disabled_at.is_(None)))
        if not identity:raise StateError('BOOTSTRAP_IDENTITY_UNKNOWN','启动身份须先完成可信登录',403)
        uid=identity['user_id'];await r.active_user(c,uid);audit=t['governance_audit_events'];actor='bootstrap:'+manifest['manifest_id']
        existing=await one(c,sa.select(audit).where(audit.c.actor_key==actor))
        if existing:
            if existing['request_sha256']!=canonical_hash(manifest):raise StateError('BOOTSTRAP_REPLAY_CONFLICT','启动清单身份冲突')
            return {'state':'already_applied','user_id':uid}
        assignments=[]
        for role in manifest['roles']:
            old=await one(c,sa.select(t['role_assignments']).where(t['role_assignments'].c.user_id==uid,t['role_assignments'].c.role_key==role,t['role_assignments'].c.revoked_at.is_(None)))
            if old:raise StateError('ROLE_ALREADY_ASSIGNED','既有角色不能通过启动清单重复授权')
            rid,eid=uuid4(),uuid4()
            await c.execute(audit.insert().values(id=eid,actor_kind='bootstrap',service_principal='deployment-bootstrap',actor_key=actor,
                owner_user_id=uid,action='access.role.grant',subject_type='role_assignment',subject_id=rid,
                permission_registry_version=REGISTRY_VERSION,outcome='applied',reason_code='signed_deployment_manifest',request_id=manifest['manifest_id'],
                idempotency_key=role,request_sha256=canonical_hash(manifest),payload={'role_key':role,'manifest_id':manifest['manifest_id'],'signature_verified':True},after_version=1))
            await c.execute(t['role_assignments'].insert().values(id=rid,user_id=uid,role_key=role,permission_registry_version=REGISTRY_VERSION,
                granted_by_user_id=None,grant_event_id=eid,expires_at=expires))
            assignments.append(rid)
        return {'state':'applied','user_id':uid,'assignment_ids':assignments}
