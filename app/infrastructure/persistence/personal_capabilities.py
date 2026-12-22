"""Owned, versioned P1 methods and save-only automation transactions.

No network clients or credentials live here. Scheduling/extraction executors are
injected by the composition root; callbacks receive the current transaction.
"""
from datetime import datetime, timedelta, timezone
from importlib.metadata import PackageNotFoundError, version
import json
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from app.domain.personal_capabilities import (REGISTRY_VERSION, ROLES, AutomationContent,
    MethodContent, PublicSnapshot, SkillRef, QuoteObservation, scheduled_slots, latest_due, price_crossing)
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.user_state import one, outbox

UTC = timezone.utc


def wire(value):
    return json.loads(json.dumps(value.model_dump(mode='json') if hasattr(value,'model_dump') else value, default=str))


def tzdb_version():
    try: return 'tzdata:'+version('tzdata')
    except PackageNotFoundError:
        # OS deployment must supply an explicit stable identity to the repository.
        return 'system-zoneinfo-unversioned'


class PersonalCapabilitiesRepository:
    def __init__(self, engine, metadata=None, *, tzdb_identity=None, capability_check=None,
                 price_source_check=None, authorization_lock=None,commit_guard=None):
        if metadata is None:
            from app.infrastructure.db.schema import metadata
        from app.infrastructure.db.personal_capabilities_schema import register_personal
        register_personal(metadata)
        self.engine, self.t = engine, metadata.tables
        self.tzdb_identity = tzdb_identity or tzdb_version()
        self.capability_check, self.price_source_check = capability_check, price_source_check
        self.authorization_lock = authorization_lock
        self.commit_guard=commit_guard

    async def now(self,c): return await c.scalar(sa.select(sa.func.clock_timestamp()))

    async def row(self,c,name,key,*,lock=False):
        t=self.t[name]; q=sa.select(t).where(t.c.id==key)
        result=await one(c,q.with_for_update() if lock else q)
        if result is None: raise StateError('NOT_FOUND','资源不存在',404)
        return result

    async def owned(self,c,name,uid,key,*,lock=False):
        row=await self.row(c,name,key,lock=lock)
        if row.get('user_id',row.get('owner_user_id'))!=uid: raise StateError('NOT_FOUND','资源不存在',404)
        from app.infrastructure.persistence.user_state import ensure_not_deleted
        await ensure_not_deleted(c,name,row)
        return row

    async def active_user(self,c,uid):
        user=await self.row(c,'users',uid)
        if user['status']!='active': raise StateError('ACCESS_DENIED','账号不可用',403)
        return user

    async def permission(self,c,uid,permission):
        await self.active_user(c,uid)
        t=self.t['role_assignments']; now=await self.now(c)
        rows=(await c.execute(sa.select(t.c.role_key).where(t.c.user_id==uid,t.c.revoked_at.is_(None),
            sa.or_(t.c.expires_at.is_(None),t.c.expires_at>now),t.c.permission_registry_version==REGISTRY_VERSION))).scalars()
        if not any(permission in ROLES.get(role,set()) for role in rows):
            raise StateError('ACCESS_DENIED','没有执行此操作的权限',403)

    async def audit(self,c,uid,action,subject_type,subject_id,*,key,payload=None,sha=None,
                    outcome='applied',reason=None,owner=None,before=None,after=None,case=None,case_version=None,service_principal=None):
        eid=case if case and case_version==1 else uuid4(); request=wire(payload or {})
        await c.execute(self.t['governance_audit_events'].insert().values(id=eid,actor_kind='service' if service_principal else 'user',
            actor_user_id=None if service_principal else uid,service_principal=service_principal,
            actor_key='service:'+service_principal if service_principal else 'user:'+str(uid),owner_user_id=owner,action=action,subject_type=subject_type,subject_id=subject_id,
            snapshot_sha256=sha,permission_registry_version=REGISTRY_VERSION,expected_subject_version=before,
            before_version=before,after_version=after,case_id=case,case_version=case_version,outcome=outcome,
            reason_code=reason,request_id=key,idempotency_key=key,request_sha256=canonical_hash(request),payload=request))
        return eid

    async def operation(self,uid,namespace,key,payload,action,*,context=None,commit_guard=None):
        if not isinstance(key,str) or not 1<=len(key)<=128:
            raise StateError('INVALID_ARGUMENT','必须提供有效幂等键',422)
        payload=wire(payload); digest=canonical_hash(payload)
        try:
            async with self.engine.begin() as c:
                await self.active_user(c,uid)
                if context is not None:
                    guard=commit_guard or self.commit_guard
                    if guard is None:raise StateError('COMMIT_GUARD_REQUIRED','执行写入缺少同事务资格检查',503)
                    await guard(c,context)
                await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),
                    {'key':canonical_hash([str(uid),namespace,key])})
                t=self.t['idempotency_records']
                old=await one(c,sa.select(t).where(t.c.user_id==uid,t.c.operation_type==namespace,t.c.idempotency_key==key))
                if old:
                    if old['input_hash']!=digest: raise StateError('IDEMPOTENCY_CONFLICT','同一幂等键对应了不同输入')
                    return old['response_body']
                opid=uuid4()
                await c.execute(self.t['operations'].insert().values(id=opid,user_id=uid,operation_type=namespace,
                    input_hash=digest,input_payload=payload,input_schema_version='personal-operation-v1',state='accepted'))
                result=wire(await action(c,opid))
                await c.execute(self.t['operations'].update().where(self.t['operations'].c.id==opid).values(state='completed',updated_at=sa.func.clock_timestamp()))
                await c.execute(t.insert().values(id=uuid4(),user_id=uid,operation_type=namespace,idempotency_key=key,
                    input_hash=digest,operation_id=opid,response_status=200,response_body=result,
                    expires_at=sa.func.clock_timestamp()+sa.text("interval '7 days'")))
                return result
        except DBAPIError as exc:
            # A concurrent conversation erase is enforced by the DB guard before
            # an operation can record private input. Return the same owner-safe
            # result as the normal repository lookup, without exposing SQL.
            if getattr(exc.orig,'sqlstate',None)=='23514' and 'Conversation deleted' in str(exc.orig):
                raise StateError('NOT_FOUND','会话已删除',404) from exc
            raise
        except StateError as exc:
            # State mutation rolled back; the rejection has its own durable audit.
            async with self.engine.begin() as c:
                audit=self.t['governance_audit_events']; actor='user:'+str(uid); ak=namespace+':'+key
                if await one(c,sa.select(audit.c.id).where(audit.c.actor_key==actor,audit.c.action=='request.rejected',audit.c.idempotency_key==ak)) is None:
                    await self.audit(c,uid,'request.rejected','operation',uuid4(),key=ak,
                        payload={'namespace':namespace,'request_sha256':digest},outcome='denied' if exc.http_status==403 else 'conflict',reason=exc.code)
            raise

    @staticmethod
    def cas(row,expected,key='lock_version'):
        if row[key]!=expected: raise StateError('VERSION_CONFLICT','内容已改变，请重新加载后操作')

    async def editable_skill(self,c,uid,sid):
        root=await self.row(c,'skills',sid,lock=True)
        if root['owner_kind']=='platform': await self.permission(c,uid,'skill.platform.edit')
        elif root['owner_user_id']!=uid: raise StateError('NOT_FOUND','方法不存在',404)
        if root['state'] in ('deleted','blocked'): raise StateError('SKILL_UNAVAILABLE','方法不可修改')
        return root

    async def sources(self,c,uid,ids,conversation_id=None):
        result=[]
        for mid in ids:
            message=await self.owned(c,'messages',uid,mid)
            if message['role'] not in ('user','assistant') or message.get('redacted_at') or (conversation_id and message['conversation_id']!=conversation_id):
                raise StateError('SOURCE_UNAVAILABLE','只能使用指定会话的可见原文',422)
            result.append(message)
        if len({x['conversation_id'] for x in result})>1: raise StateError('SOURCE_SCOPE','来源不能跨会话',422)
        return result

    async def insert_revision(self,c,uid,sid,content,opid,number,*,source_kind='manual',sources=(),publication=None,copied=None):
        payload=content.model_dump(mode='json'); rid=uuid4(); digest=canonical_hash(payload)
        await c.execute(self.t['skill_revisions'].insert().values(id=rid,skill_id=sid,revision_number=number,
            **payload,source_kind=source_kind,source_refs=[{'message_id':str(x['id']),'conversation_id':str(x['conversation_id'])} for x in sources],
            source_publication_id=publication,copied_from_revision_id=copied,content_sha256=digest,input_hash=canonical_hash([payload,source_kind]),
            created_by_user_id=uid,source_operation_id=opid))
        return await self.row(c,'skill_revisions',rid)

    async def create_skill(self,uid,data,key,*,platform=False,source_kind=None,context=None,commit_guard=None):
        async def action(c,opid):
            if platform: await self.permission(c,uid,'skill.platform.edit')
            sources=await self.sources(c,uid,data.source_message_ids)
            sid=uuid4(); t=self.t['skills']
            await c.execute(t.insert().values(id=sid,owner_kind='platform' if platform else 'user',owner_user_id=None if platform else uid,
                created_by_user_id=uid,state='draft'))
            revision=await self.insert_revision(c,uid,sid,data.content,opid,1,source_kind=source_kind or ('platform_authored' if platform else 'manual'),sources=sources)
            active=data.confirm_save and not platform
            await c.execute(t.update().where(t.c.id==sid).values(latest_revision_id=revision['id'],active_revision_id=revision['id'] if active else None,state='active' if active else 'draft'))
            await self.audit(c,uid,'skill.create','skill',sid,key=key,owner=uid,sha=revision['content_sha256'],payload={'activated':active})
            return {'skill':await self.row(c,'skills',sid),'revision':revision}
        return await self.operation(uid,'skill.create.platform' if platform else 'skill.create',key,data,action,context=context,commit_guard=commit_guard)

    async def revise_skill(self,uid,sid,data,key):
        async def action(c,opid):
            root=await self.editable_skill(c,uid,sid); self.cas(root,data.expected_lock_version)
            if root['latest_revision_id']!=data.expected_latest_revision_id: raise StateError('VERSION_CONFLICT','方法版本已改变')
            old=await self.row(c,'skill_revisions',root['latest_revision_id'])
            revision=await self.insert_revision(c,uid,sid,data.content,opid,old['revision_number']+1,
                source_kind='publication_copy' if old['source_publication_id'] else 'manual',
                publication=old['source_publication_id'],copied=old['copied_from_revision_id'],
                sources=await self.sources(c,uid,data.source_message_ids))
            values={'latest_revision_id':revision['id'],'lock_version':root['lock_version']+1,'updated_at':sa.func.clock_timestamp()}
            if data.confirm_save and root['owner_kind']=='user': values.update(active_revision_id=revision['id'],state='active')
            await c.execute(self.t['skills'].update().where(self.t['skills'].c.id==sid).values(**values))
            await self.audit(c,uid,'skill.revise','skill',sid,key=key,sha=revision['content_sha256'],owner=root['owner_user_id'],before=root['lock_version'],after=root['lock_version']+1)
            return {'skill':await self.row(c,'skills',sid),'revision':revision}
        return await self.operation(uid,'skill.revise',key,{'id':sid,'data':data.model_dump(mode='json')},action)

    async def control_skill(self,uid,sid,command,data,key,*,context=None,commit_guard=None):
        if command not in ('activate','pause','delete'): raise StateError('INVALID_ARGUMENT','不支持的操作',422)
        async def action(c,opid):
            root=await self.editable_skill(c,uid,sid); self.cas(root,data.expected_lock_version)
            t=self.t['skills']; values={'lock_version':root['lock_version']+1,'updated_at':sa.func.clock_timestamp()}
            if command=='activate':
                if root['owner_kind']!='user': raise StateError('INVALID_STATE','平台方法需审核发布',409)
                rev=await self.row(c,'skill_revisions',data.revision_id)
                if rev['skill_id']!=sid or data.revision_id!=root['latest_revision_id'] or rev['content_sha256']!=data.content_sha256:
                    raise StateError('VERSION_CONFLICT','需确认准确方法版本及SHA')
                values.update(state='active',active_revision_id=rev['id'])
            elif command=='pause': values.update(state='paused')
            else:
                values.update(state='deleted',active_revision_id=None,deleted_at=sa.func.clock_timestamp())
                await c.execute(t.update().where(t.c.id==sid).values(**values))
                pubs=self.t['skill_publications']
                await c.execute(pubs.update().where(pubs.c.skill_id==sid,pubs.c.state.in_(['submitted','approved','published'])).values(
                    state='withdrawn',is_current=False,withdrawn_at=sa.func.clock_timestamp(),withdrawal_reason_code='owner_deleted',lock_version=pubs.c.lock_version+1))
                revs=self.t['skill_revisions']
                await c.execute(revs.update().where(revs.c.skill_id==sid,revs.c.redacted_at.is_(None)).values(title=None,summary=None,body_markdown=None,
                    domain_keys=[],capability_keys=[],tags=[],keywords=[],applicability={},evidence_requirements={},stop_conditions={},source_refs=[],redacted_at=sa.func.clock_timestamp()))
                await outbox(c,'skill.private_cleanup',sid,{'skill_id':str(sid),'owner_user_id':str(uid)})
            await c.execute(t.update().where(t.c.id==sid).values(**values))
            await self.audit(c,uid,'skill.'+command,'skill',sid,key=key,owner=root['owner_user_id'],before=root['lock_version'],after=root['lock_version']+1)
            return await self.row(c,'skills',sid)
        return await self.operation(uid,'skill.'+command,key,{'id':sid,'data':data.model_dump(mode='json')},action,context=context,commit_guard=commit_guard)

    async def directory(self,uid,scope,*,domain=None,capability=None,query=None,limit=50,offset=0,with_total=False):
        if scope not in ('personal','platform','community') or not 1<=limit<=100 or offset<0: raise StateError('INVALID_ARGUMENT','无效目录',422)
        async with self.engine.connect() as c:
            await self.active_user(c,uid); t=self.t; roots=t['skills']; rev=t['skill_revisions']; pub=t['skill_publications']
            if scope=='personal':
                q=sa.select(roots,rev.c.title,rev.c.summary,rev.c.content_sha256).join(rev,rev.c.id==roots.c.latest_revision_id).where(roots.c.owner_user_id==uid,roots.c.state!='deleted')
                if domain: q=q.where(rev.c.domain_keys.contains([domain]))
                if capability: q=q.where(rev.c.capability_keys.contains([capability]))
                if query:q=q.where(sa.or_(rev.c.title.ilike('%'+query+'%'),rev.c.keywords.contains([query]),rev.c.tags.contains([query])))
            else:
                q=sa.select(pub.c.id,pub.c.skill_id,pub.c.revision_id,pub.c.snapshot,pub.c.snapshot_sha256,pub.c.published_at).join(roots,roots.c.id==pub.c.skill_id).where(
                    pub.c.channel==scope,pub.c.state=='published',pub.c.is_current,roots.c.state.not_in(['blocked','deleted']))
                if domain:q=q.where(pub.c.snapshot['domain_keys'].contains([domain]))
                if capability:q=q.where(pub.c.snapshot['capability_keys'].contains([capability]))
                if query:q=q.where(sa.or_(pub.c.snapshot['title'].astext.ilike('%'+query+'%'),pub.c.snapshot['keywords'].contains([query]),pub.c.snapshot['tags'].contains([query])))
            total=await c.scalar(sa.select(sa.func.count()).select_from(q.subquery())) if with_total else None
            items=[dict(x) for x in (await c.execute(q.order_by(roots.c.created_at.desc(),roots.c.id).offset(offset).limit(limit))).mappings()]
            return {'items':items,'total':total} if with_total else items

    async def get_skill(self,uid,sid):
        async with self.engine.connect() as c:
            root=await self.row(c,'skills',sid)
            if root['owner_kind']=='platform': await self.permission(c,uid,'skill.platform.edit')
            elif root['owner_user_id']!=uid: raise StateError('NOT_FOUND','方法不存在',404)
            rev=await self.row(c,'skill_revisions',root['latest_revision_id'])
            return {'skill':root,'revision':rev}

    async def discover_methods_on(self,c,uid,domain_key,capability,query='',limit=5):
        """Bounded scope/keyword discovery; suggestions do not activate or bind."""
        if not 1<=limit<=10 or len(query)>1000:raise StateError('INVALID_ARGUMENT','发现请求范围无效',422)
        await self.active_user(c,uid);s,r,p=self.t['skills'],self.t['skill_revisions'],self.t['skill_publications']
        personal=[dict(x) for x in (await c.execute(sa.select(r).join(s,s.c.active_revision_id==r.c.id).where(
            s.c.owner_user_id==uid,s.c.state=='active',r.c.domain_keys.contains([domain_key]),r.c.capability_keys.contains([capability])).order_by(s.c.updated_at.desc()).limit(100))).mappings()]
        public=[dict(x) for x in (await c.execute(sa.select(p).join(s,s.c.id==p.c.skill_id).where(p.c.is_current,p.c.state=='published',
            s.c.state.not_in(['blocked','deleted','paused']),p.c.snapshot['domain_keys'].contains([domain_key]),
            p.c.snapshot['capability_keys'].contains([capability])).order_by(p.c.published_at.desc()).limit(100))).mappings()]
        candidates=[]
        for row in personal:
            candidates.append({'ref':{'skill_id':row['skill_id'],'revision_id':row['id'],'publication_id':None,'content_sha256':row['content_sha256']},
                'scope':'personal','title':row['title'],'summary':row['summary'],'keywords':row['keywords']+row['tags']})
        for row in public:
            data=row['snapshot'];candidates.append({'ref':{'skill_id':row['skill_id'],'revision_id':row['revision_id'],'publication_id':row['id'],'content_sha256':row['snapshot_sha256']},
                'scope':row['channel'],'title':data['title'],'summary':data['summary'],'keywords':data.get('keywords',[])+data.get('tags',[])})
        normalized=query.casefold();accepted=[]
        for index,candidate in enumerate(candidates):
            try:await self.method_content_on(c,uid,candidate['ref'],new_binding=True)
            except StateError:continue
            score=sum(1 for token in candidate['keywords'] if token.casefold() in normalized)
            candidate.pop('keywords');candidate.update(trust='reference_only',tool_grants=[],scope_match=True)
            accepted.append((score,index,candidate))
        return [item[2] for item in sorted(accepted,key=lambda x:(-x[0],x[1]))[:limit]]

    async def discover_methods(self,uid,domain_key,capability,query='',limit=5):
        async with self.engine.connect() as c:return await self.discover_methods_on(c,uid,domain_key,capability,query,limit)

    async def submit_publication(self,uid,sid,data,key):
        sid=UUID(str(sid))
        async def action(c,opid):
            root=await self.editable_skill(c,uid,sid); self.cas(root,data.expected_lock_version)
            rev=await self.row(c,'skill_revisions',data.revision_id)
            if rev['skill_id']!=sid or rev['id']!=root['latest_revision_id'] or rev['redacted_at']:
                raise StateError('VERSION_CONFLICT','只能提交当前完整版本')
            channel='platform' if root['owner_kind']=='platform' else 'community'; p=self.t['skill_publications']
            count=await c.scalar(sa.select(sa.func.coalesce(sa.func.max(p.c.publication_number),0)).where(p.c.skill_id==sid,p.c.channel==channel))
            pid=uuid4()
            await c.execute(p.insert().values(id=pid,skill_id=sid,revision_id=rev['id'],channel=channel,publication_number=count+1,
                snapshot=data.snapshot.model_dump(mode='json'),snapshot_sha256=data.snapshot_sha256,source_revision_sha256=rev['content_sha256'],
                state='submitted',submitted_by_user_id=uid,evaluation_manifest=data.evaluation_manifest))
            await c.execute(self.t['skills'].update().where(self.t['skills'].c.id==sid).values(lock_version=root['lock_version']+1))
            await self.audit(c,uid,'skill.publication.submit','skill_publication',pid,key=key,sha=data.snapshot_sha256,owner=root['owner_user_id'],payload={'public_consent':True})
            return await self.row(c,'skill_publications',pid)
        return await self.operation(uid,'skill.publication.submit',key,{'id':sid,'data':data.model_dump(mode='json')},action)

    async def publication_action(self,uid,pid,command,data,key):
        pid=UUID(str(pid))
        permissions={'review':'skill.publication.review','publish':'skill.publication.publish','block':'skill.safety.block'}
        if command not in (*permissions,'withdraw'): raise StateError('INVALID_ARGUMENT','不支持的操作',422)
        async def action(c,opid):
            if command in permissions: await self.permission(c,uid,permissions[command])
            peek=await self.row(c,'skill_publications',pid);root=await self.row(c,'skills',peek['skill_id'],lock=True)
            pub=await self.row(c,'skill_publications',pid,lock=True)
            self.cas(pub,data.expected_lock_version)
            if pub['snapshot_sha256']!=data.snapshot_sha256: raise StateError('VERSION_CONFLICT','审核快照SHA已改变')
            if command=='withdraw':
                if root['owner_kind']=='user' and root['owner_user_id']!=uid: await self.permission(c,uid,'governance.case.manage')
                elif root['owner_kind']=='platform': await self.permission(c,uid,'skill.platform.edit')
            elif root['state'] in ('deleted','blocked') and command!='block': raise StateError('SKILL_UNAVAILABLE','方法不可发布')
            values={'lock_version':pub['lock_version']+1}; eventaction='skill.publication.'+command
            if command=='review':
                if pub['state']!='submitted' or data.decision not in ('approve','reject'): raise StateError('INVALID_STATE','待审记录及审批决定不符')
                eventaction='skill.publication.'+data.decision
                values['state']='approved' if data.decision=='approve' else 'rejected'
            elif command=='publish':
                if pub['state']!='approved' or pub['review_event_id']!=data.review_event_id: raise StateError('APPROVAL_REQUIRED','需引用此快照的准确审批')
                review=await self.row(c,'governance_audit_events',data.review_event_id)
                if review['action']!='skill.publication.approve' or review['subject_id']!=pid or review['snapshot_sha256']!=data.snapshot_sha256 or review['outcome']!='applied':
                    raise StateError('APPROVAL_REQUIRED','审批与快照不一致')
                p=self.t['skill_publications']
                await c.execute(p.update().where(p.c.skill_id==pub['skill_id'],p.c.channel==pub['channel'],p.c.is_current).values(is_current=False,lock_version=p.c.lock_version+1))
                values.update(state='published',is_current=True,published_at=sa.func.clock_timestamp())
            elif command=='withdraw': values.update(state='withdrawn',is_current=False,withdrawn_at=sa.func.clock_timestamp(),withdrawal_reason_code=data.reason_code)
            else: values.update(state='blocked',is_current=False,blocked_at=sa.func.clock_timestamp(),block_reason_code=data.reason_code)
            eid=await self.audit(c,uid,eventaction,'skill_publication',pid,key=key,sha=data.snapshot_sha256,owner=root['owner_user_id'],
                before=pub['lock_version'],after=pub['lock_version']+1,reason=data.reason_code)
            if command=='review' and data.decision=='approve':values['review_event_id']=eid
            await c.execute(self.t['skill_publications'].update().where(self.t['skill_publications'].c.id==pid).values(**values))
            await outbox(c,'skill.publication_changed',pid,{'publication_id':str(pid),'state':values['state']})
            return await self.row(c,'skill_publications',pid)
        return await self.operation(uid,'skill.publication.'+command,key,{'id':pid,'data':data.model_dump(mode='json')},action)

    async def lineage(self,c,revision):
        seen=set(); current=revision
        while current:
            if current['id'] in seen or len(seen)>=64: raise StateError('SKILL_LINEAGE_INVALID','方法来源链异常')
            seen.add(current['id']); root=await self.row(c,'skills',current['skill_id'])
            if root['state']=='blocked': raise StateError('SKILL_BLOCKED','方法已因安全问题停用')
            if current['source_publication_id']:
                pub=await self.row(c,'skill_publications',current['source_publication_id'])
                if pub['state']=='blocked': raise StateError('SKILL_BLOCKED','方法来源已因安全问题停用')
            current=await self.row(c,'skill_revisions',current['copied_from_revision_id']) if current['copied_from_revision_id'] else None

    async def method_content_on(self,c,uid,ref,*,new_binding):
        ref=SkillRef.model_validate(ref); root=await self.row(c,'skills',ref.skill_id); rev=await self.row(c,'skill_revisions',ref.revision_id)
        if rev['skill_id']!=root['id']: raise StateError('SKILL_IDENTITY','方法版本归属不符')
        if root['state'] in ('blocked','deleted','paused'): raise StateError('SKILL_UNAVAILABLE','方法已停用')
        await self.lineage(c,rev)
        if ref.publication_id:
            pub=await self.row(c,'skill_publications',ref.publication_id)
            if pub['skill_id']!=root['id'] or pub['revision_id']!=rev['id'] or pub['state']!='published' or (new_binding and not pub['is_current']):
                raise StateError('SKILL_UNAVAILABLE','公开方法已下架或不是所选版本')
            content=PublicSnapshot.model_validate(pub['snapshot']).model_dump(mode='json'); digest=pub['snapshot_sha256']
        else:
            if root['owner_kind']!='user' or root['owner_user_id']!=uid: raise StateError('NOT_FOUND','方法不存在',404)
            if root['state']!='active' or (new_binding and root['active_revision_id']!=ref.revision_id) or rev['redacted_at']:
                raise StateError('SKILL_UNAVAILABLE','仅明确保存的个人方法可使用')
            content={k:rev[k] for k in MethodContent.model_fields};digest=rev['content_sha256']
        if digest!=ref.content_sha256 or canonical_hash(content)!=digest: raise StateError('SKILL_HASH_MISMATCH','方法内容身份不符')
        return content

    async def copy_publication(self,uid,pid,key):
        pid=UUID(str(pid))
        async def action(c,opid):
            pub=await self.row(c,'skill_publications',pid);ref=SkillRef(skill_id=pub['skill_id'],revision_id=pub['revision_id'],publication_id=pid,content_sha256=pub['snapshot_sha256'])
            content=await self.method_content_on(c,uid,ref,new_binding=True)
            personal=MethodContent.model_validate({**{k:content[k] for k in MethodContent.model_fields if k!='schema_version'},'schema_version':'skill-v1'})
            sid=uuid4();await c.execute(self.t['skills'].insert().values(id=sid,owner_kind='user',owner_user_id=uid,created_by_user_id=uid,state='active'))
            rev=await self.insert_revision(c,uid,sid,personal,opid,1,source_kind='publication_copy',publication=pid,copied=pub['revision_id'])
            await c.execute(self.t['skills'].update().where(self.t['skills'].c.id==sid).values(latest_revision_id=rev['id'],active_revision_id=rev['id']))
            await self.audit(c,uid,'skill.copy','skill',sid,key=key,owner=uid,sha=rev['content_sha256'],payload={'source_publication_id':str(pid)})
            return {'skill':await self.row(c,'skills',sid),'revision':rev}
        return await self.operation(uid,'skill.copy',key,{'publication_id':pid},action)

    async def bind_skill_on(self,c,uid,run_id,ref,*,origin,source_message_id=None):
        if origin not in ('explicit_personal','explicit_platform','explicit_community','auto_personal','auto_platform','auto_community'):
            raise StateError('INVALID_ARGUMENT','无效选择来源',422)
        run=await self.owned(c,'runs',uid,run_id)
        if run['state'] not in ('queued','running'):raise StateError('RUN_NOT_ACTIVE','已结束的执行不能改变方法')
        ref=SkillRef.model_validate(ref)
        old=await one(c,sa.select(self.t['run_skill_bindings']).where(self.t['run_skill_bindings'].c.run_id==run_id,self.t['run_skill_bindings'].c.skill_id==ref.skill_id))
        if old and (old['revision_id']!=ref.revision_id or old['content_sha256']!=ref.content_sha256):
            raise StateError('SKILL_FROZEN','本次执行已冻结另一方法版本')
        content=await self.method_content_on(c,uid,ref,new_binding=old is None)
        scope=(await self.row(c,'skill_publications',ref.publication_id))['channel'] if ref.publication_id else 'personal'
        if not origin.endswith('_'+scope):raise StateError('SKILL_ORIGIN_MISMATCH','选择来源与目录不一致',422)
        if source_message_id: await self.sources(c,uid,[source_message_id],run['conversation_id'])
        if old:
            return old
        bid=uuid4();await c.execute(self.t['run_skill_bindings'].insert().values(id=bid,run_id=run_id,user_id=uid,
            **ref.model_dump(),selection_origin=origin,applicability_fingerprint=canonical_hash(content['applicability']),
            policy_version='skill-load-v1',reason_code='user_selected' if origin.startswith('explicit') else 'scope_match',source_message_id=source_message_id,
            metadata={'trust':'reference_only','grants':[]}))
        return await self.row(c,'run_skill_bindings',bid)

    async def load_run_skills_on(self,c,uid,run_id,domain_key,capability):
        await self.owned(c,'runs',uid,run_id); t=self.t['run_skill_bindings']
        rows=(await c.execute(sa.select(t).where(t.c.run_id==run_id,t.c.user_id==uid).order_by(t.c.selected_at))).mappings()
        loaded=[]
        for binding in rows:
            try:
                content=await self.method_content_on(c,uid,{k:binding[k] for k in SkillRef.model_fields},new_binding=False)
                if domain_key not in content['domain_keys'] or capability not in content['capability_keys']:
                    raise StateError('SKILL_NOT_APPLICABLE','所选方法不适用于当前任务')
                loaded.append({'binding_id':str(binding['id']),'content_sha256':binding['content_sha256'],'trust':'reference_only',
                    'content':content,'tool_grants':[]})
                await c.execute(t.update().where(t.c.id==binding['id']).values(load_state='loaded',loaded_at=sa.func.clock_timestamp(),last_checked_at=sa.func.clock_timestamp()))
            except StateError as exc:
                await c.execute(t.update().where(t.c.id==binding['id']).values(load_state='blocked',reason_code=exc.code,last_checked_at=sa.func.clock_timestamp()))
                if binding['selection_origin'].startswith('explicit'):
                    raise StateError('SELECTED_SKILL_UNAVAILABLE','所选方法不可使用，请更换方法或明确继续普通推荐',409,binding_id=str(binding['id']),reason_code=exc.code) from exc
        return loaded

    async def grant_role(self,uid,data,key):
        async def action(c,opid):
            await self.permission(c,uid,'access.role.grant');await self.active_user(c,data.user_id)
            if uid==data.user_id:raise StateError('SELF_GRANT_FORBIDDEN','不能向自己授权',403)
            now=await self.now(c)
            if data.expires_at and (data.expires_at.tzinfo is None or data.expires_at<=now):raise StateError('INVALID_ARGUMENT','过期时间无效',422)
            t=self.t['role_assignments'];old=await one(c,sa.select(t).where(t.c.user_id==data.user_id,t.c.role_key==data.role_key,t.c.revoked_at.is_(None)).with_for_update())
            if old:raise StateError('ROLE_ALREADY_ASSIGNED','请先撤销既有授权后重新授予')
            rid=uuid4();eid=await self.audit(c,uid,'access.role.grant','role_assignment',rid,key=key,owner=data.user_id,payload={'role_key':data.role_key},after=1)
            await c.execute(t.insert().values(id=rid,user_id=data.user_id,role_key=data.role_key,permission_registry_version=REGISTRY_VERSION,
                granted_by_user_id=uid,grant_event_id=eid,expires_at=data.expires_at))
            return await self.row(c,'role_assignments',rid)
        return await self.operation(uid,'access.role.grant',key,data,action)

    async def revoke_role(self,uid,rid,data,key):
        async def action(c,opid):
            await self.permission(c,uid,'access.role.revoke');row=await self.row(c,'role_assignments',rid,lock=True);self.cas(row,data.expected_version,'version')
            if row['revoked_at']:raise StateError('ROLE_REVOKED','授权已撤销')
            eid=await self.audit(c,uid,'access.role.revoke','role_assignment',rid,key=key,owner=row['user_id'],before=row['version'],after=row['version']+1,reason=data.reason_code)
            await c.execute(self.t['role_assignments'].update().where(self.t['role_assignments'].c.id==rid).values(revoked_at=sa.func.clock_timestamp(),revoked_by_user_id=uid,revoke_event_id=eid,version=row['version']+1))
            return await self.row(c,'role_assignments',rid)
        return await self.operation(uid,'access.role.revoke',key,{'id':rid,'data':data.model_dump(mode='json')},action)

    async def list_roles(self,uid):
        async with self.engine.connect() as c:
            await self.permission(c,uid,'access.role.grant')
            return [dict(x) for x in (await c.execute(sa.select(self.t['role_assignments']).order_by(self.t['role_assignments'].c.created_at.desc()).limit(200))).mappings()]

    async def open_case(self,uid,data,key):
        async def action(c,opid):
            pub=await self.row(c,'skill_publications',data.publication_id)
            if pub['state'] not in ('published','withdrawn','blocked'):raise StateError('NOT_FOUND','公开方法不存在',404)
            cid=uuid4();await self.audit(c,uid,'governance.case.open','skill_publication',data.publication_id,key=key,owner=uid,
                sha=pub['snapshot_sha256'],case=cid,case_version=1,reason=data.reason_code,payload={'description':data.description,'state':'open'})
            return {'case_id':cid,'case_version':1,'state':'open'}
        return await self.operation(uid,'governance.case.open',key,data,action)

    async def case_action(self,uid,cid,data,key):
        async def action(c,opid):
            t=self.t['governance_audit_events'];first=await one(c,sa.select(t).where(t.c.case_id==cid,t.c.case_version==1).with_for_update())
            if not first:raise StateError('NOT_FOUND','工单不存在',404)
            latest=await one(c,sa.select(t).where(t.c.case_id==cid).order_by(t.c.case_version.desc()).limit(1));self.cas(latest,data.expected_case_version,'case_version')
            if data.action=='appeal':
                if first['owner_user_id']!=uid:raise StateError('NOT_FOUND','工单不存在',404)
                if latest['payload'].get('state') not in ('resolved','dismissed'):raise StateError('INVALID_STATE','该工单尚未结束')
            else:await self.permission(c,uid,'governance.case.manage')
            if data.action=='resolve':
                if not data.disposition_event_id:raise StateError('DISPOSITION_REQUIRED','结案需要准确处置记录',422)
                disposition=await self.row(c,'governance_audit_events',data.disposition_event_id)
                if disposition['subject_id']!=first['subject_id'] or disposition['action'] not in ('skill.publication.withdraw','skill.publication.block') or disposition['outcome']!='applied':
                    raise StateError('DISPOSITION_REQUIRED','处置记录不属于该方法',422)
            state={'resolve':'resolved','dismiss':'dismissed','appeal':'appealed','triage':'in_review','request_changes':'needs_action'}[data.action]
            await self.audit(c,uid,'governance.case.'+data.action,first['subject_type'],first['subject_id'],key=key,
                owner=first['owner_user_id'],sha=first['snapshot_sha256'],case=cid,case_version=latest['case_version']+1,
                reason=data.reason_code,payload={'state':state,'disposition_event_id':str(data.disposition_event_id) if data.disposition_event_id else None})
            return {'case_id':cid,'case_version':latest['case_version']+1,'state':state}
        return await self.operation(uid,'governance.case.'+data.action,key,{'id':cid,'data':data.model_dump(mode='json')},action)

    async def get_case(self,uid,cid):
        async with self.engine.connect() as c:
            t=self.t['governance_audit_events'];rows=[dict(x) for x in (await c.execute(sa.select(t).where(t.c.case_id==cid).order_by(t.c.case_version))).mappings()]
            if not rows:raise StateError('NOT_FOUND','工单不存在',404)
            if rows[0]['owner_user_id']==uid:
                return {'case_id':cid,'events':[{'case_version':x['case_version'],'state':x['payload'].get('state'),'created_at':x['created_at']} for x in rows]}
            await self.permission(c,uid,'governance.case.manage');return {'case_id':cid,'events':rows}

    async def target_on(self,c,uid,content):
        """Freeze accurate inputs, never infer another task from conversation focus."""
        if content.intent_kind=='reminder':
            if content.conversation_id or content.task_id:raise StateError('INVALID_ARGUMENT','普通提醒不绑定推荐任务',422)
            return {'target_mode':'no_target','effect_policy':'save_only'}
        task=await self.owned(c,'conversation_tasks',uid,content.task_id)
        if task['conversation_id']!=content.conversation_id:raise StateError('TARGET_SCOPE','任务不属于指定会话',422)
        conversation=await self.owned(c,'conversations',uid,content.conversation_id)
        if conversation['state']!='active' or task['state']=='archived':raise StateError('TARGET_UNAVAILABLE','任务已归档')
        if self.capability_check:
            capability=await self.capability_check(c,uid,task)
        else:
            e,p=self.t['capability_entries'],self.t['capability_publications']
            capability=await one(c,sa.select(e).join(p,e.c.publication_id==p.c.id).where(p.c.state=='active',
                e.c.domain_key==task['domain_key'],e.c.capability==task['capability'],e.c.status=='recommendation_enabled'))
        if not capability:raise StateError('CAPABILITY_UNAVAILABLE','该任务当前不支持自动检查')
        requirement_id=task['requirement_id']
        if content.target.mode=='follow_latest_task':
            requirement=await self.owned(c,'requirements',uid,requirement_id)
            rid=requirement['current_revision_id']; bid=None
            if task['current_result_id']:
                result=await self.row(c,'recommendation_results',task['current_result_id']);bid=result['build_version_id']
        else:rid,bid=content.target.requirement_revision_id,content.target.build_version_id
        revision=await self.owned(c,'requirement_revisions',uid,rid)
        if revision['requirement_id']!=requirement_id:raise StateError('TARGET_SCOPE','需求版本属于其他任务',422)
        if bid:
            build=await self.owned(c,'build_versions',uid,bid); root=await self.owned(c,'builds',uid,build['build_id'])
            if root['requirement_id']!=requirement_id or root['conversation_id']!=content.conversation_id:
                raise StateError('TARGET_SCOPE','配置属于其他任务',422)
            if content.target.mode=='fixed_version' and build['requirement_revision_id']!=rid:raise StateError('TARGET_SCOPE','固定版本与需求不符',422)
        if content.skill:await self.method_content_on(c,uid,content.skill,new_binding=True)
        if content.intent_kind=='price_watch':
            if not self.price_source_check or not await self.price_source_check(c,uid,content.target.product_id,content.target.quote_source_id):
                raise StateError('CURRENT_PRICE_SOURCE_REQUIRED','当前没有可持续更新的批准报价源，请使用普通提醒',409)
        return {'target_mode':content.target.mode,'conversation_id':str(content.conversation_id),'task_id':str(content.task_id),
            'requirement_revision_id':str(rid),'base_build_version_id':str(bid) if bid else None,
            'domain_key':task['domain_key'],'capability':task['capability'],'requirement_input_hash':revision['input_hash'],
            'capability_publication_id':str(capability.get('publication_id',capability.get('id'))),
            'skill':content.skill.model_dump(mode='json') if content.skill else None,'effect_policy':'save_only'}

    async def preview_on(self,c,uid,content,generated_at):
        now=await self.now(c)
        if generated_at.tzinfo is None or generated_at>now+timedelta(seconds=5) or now-generated_at>timedelta(minutes=15):
            raise StateError('PREVIEW_EXPIRED','请重新查看计划后确认',409)
        target=await self.target_on(c,uid,content)
        slots=scheduled_slots(content.schedule,generated_at-timedelta(microseconds=1),limit=5)
        if not slots:raise StateError('SCHEDULE_EMPTY','有效期内没有后续执行时间',422)
        manifest={'content':content.model_dump(mode='json'),'target':target,'tzdb_version':self.tzdb_identity,'generated_at':generated_at.isoformat()}
        return {'preview_sha256':canonical_hash(manifest),'preview_generated_at':generated_at,'next_occurrences':slots,
            'target':target,'effect_policy':'save_only','tzdb_version':self.tzdb_identity,'valid_for_seconds':900}

    async def preview_automation(self,uid,content):
        async with self.engine.connect() as c:
            await self.active_user(c,uid);return await self.preview_on(c,uid,content,await self.now(c))

    async def check_preview(self,c,uid,data):
        p=await self.preview_on(c,uid,data.content,data.preview_generated_at)
        if p['preview_sha256']!=data.preview_sha256:raise StateError('PREVIEW_CHANGED','计划或引用内容发生变化，请重新确认')
        return p

    async def insert_automation_revision(self,c,uid,did,content,opid,number,*,parent=None,approved=False,target=None,key):
        rid=uuid4();payload=content.model_dump(mode='json');digest=canonical_hash(payload);now=await self.now(c)
        consent=None
        if approved:consent=await self.audit(c,uid,'automation.authorization.approve','automation_revision',rid,
            key=key,owner=uid,sha=digest,payload={'definition_id':str(did),'effect_policy':'save_only'})
        schedule=content.schedule;cost=content.model_cost
        await c.execute(self.t['automation_revisions'].insert().values(id=rid,definition_id=did,user_id=uid,
            revision_number=number,parent_revision_id=parent,schema_version='automation-v1',intent_kind=content.intent_kind,instructions=content.instructions,
            target_mode=content.target.mode,target_refs=content.target.model_dump(mode='json'),fixed_requirement_revision_id=content.target.requirement_revision_id,
            fixed_build_version_id=content.target.build_version_id,skill_id=content.skill.skill_id if content.skill else None,
            skill_revision_id=content.skill.revision_id if content.skill else None,skill_publication_id=content.skill.publication_id if content.skill else None,
            skill_content_sha256=content.skill.content_sha256 if content.skill else None,schedule_kind=schedule.kind,timezone=schedule.timezone,
            tzdb_version=self.tzdb_identity,once_at=schedule.once_at,local_time=schedule.local_time,weekdays=schedule.weekdays,
            starts_at=schedule.starts_at,ends_at=schedule.ends_at,effective_from_at=now,dst_gap_policy=schedule.dst_gap_policy,dst_fold_policy=schedule.dst_fold_policy,
            misfire_policy=schedule.misfire_policy,catchup_window_seconds=schedule.catchup_window_seconds,max_catchup_count=schedule.max_catchup_count,
            execution_timeout_seconds=content.execution_timeout_seconds,max_attempts=content.max_attempts,retry_policy_version='automation-retry-v1',
            notification_policy=content.notification_policy,price_rule=content.price_rule.model_dump(mode='json') if content.price_rule else None,
            permission_binding=target or {},consent_event_id=consent,model_cost_authorization_id=cost.authorization_id,
            single_execution_cost_limit=cost.single_execution_limit,period_cost_limit=cost.period_limit,lifetime_cost_limit=cost.lifetime_limit,
            cost_currency=cost.currency,input_sha256=digest,created_by_operation_id=opid,payload=payload))
        return await self.row(c,'automation_revisions',rid)

    async def create_automation(self,uid,data,key):
        async def action(c,opid):
            preview=await self.check_preview(c,uid,data);did=uuid4()
            await c.execute(self.t['automation_definitions'].insert().values(id=did,user_id=uid,conversation_id=data.content.conversation_id,
                task_id=data.content.task_id,name=data.content.name,state='draft',cost_period_policy={'kind':'calendar_month','timezone':'Asia/Shanghai'}))
            revision=await self.insert_automation_revision(c,uid,did,data.content,opid,1,target=preview['target'],key=key)
            await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(current_revision_id=revision['id']))
            return {'definition':await self.row(c,'automation_definitions',did),'revision':revision}
        return await self.operation(uid,'automation.create',key,data,action)

    async def invalidate_occurrence_on(self,c,root,reason):
        if not root['active_occurrence_id']:return
        occurrence=await self.row(c,'automation_occurrences',root['active_occurrence_id'],lock=True)
        if occurrence['state'] not in ('queued','running'):return
        await c.execute(self.t['automation_occurrences'].update().where(self.t['automation_occurrences'].c.id==occurrence['id']).values(
            state='cancelled',reason_code=reason,finished_at=sa.func.clock_timestamp()))
        await outbox(c,'automation.cancel_requested',occurrence['id'],{'occurrence_id':str(occurrence['id']),
            'run_id':str(occurrence['run_id']) if occurrence['run_id'] else None,'reason':reason})

    async def edit_automation(self,uid,did,data,key):
        async def action(c,opid):
            root=await self.owned(c,'automation_definitions',uid,did,lock=True);self.cas(root,data.expected_row_version,'row_version')
            if root['state']=='deleted':raise StateError('NOT_FOUND','计划已删除',404)
            preview=await self.check_preview(c,uid,data);old=await self.row(c,'automation_revisions',root['current_revision_id'])
            if root['conversation_id']!=data.content.conversation_id or root['task_id']!=data.content.task_id:
                raise StateError('TARGET_SCOPE','改变所属任务请新建计划',422)
            await self.invalidate_occurrence_on(c,root,'definition_edited')
            rev=await self.insert_automation_revision(c,uid,did,data.content,opid,old['revision_number']+1,parent=old['id'],target=preview['target'],key=key)
            await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(name=data.content.name,
                state='draft',state_reason='confirmation_required',current_revision_id=rev['id'],control_epoch=root['control_epoch']+1,
                row_version=root['row_version']+1,active_occurrence_id=None,next_scheduled_for_at=None,updated_at=sa.func.clock_timestamp()))
            await self.audit(c,uid,'automation.edit','automation_definition',did,key=key,owner=uid,sha=rev['input_sha256'],before=root['row_version'],after=root['row_version']+1)
            return {'definition':await self.row(c,'automation_definitions',did),'revision':rev}
        return await self.operation(uid,'automation.edit',key,{'id':did,'data':data.model_dump(mode='json')},action)

    async def control_automation(self,uid,did,command,data,key):
        if command not in ('enable','pause','delete'):raise StateError('INVALID_ARGUMENT','不支持的操作',422)
        async def action(c,opid):
            root=await self.owned(c,'automation_definitions',uid,did,lock=True);self.cas(root,data.expected_row_version,'row_version')
            if root['state']=='deleted':raise StateError('NOT_FOUND','计划已删除',404)
            values={'control_epoch':root['control_epoch']+1,'row_version':root['row_version']+1,'active_occurrence_id':None,
                'updated_at':sa.func.clock_timestamp(),'next_scheduled_for_at':None}
            await self.invalidate_occurrence_on(c,root,'definition_'+command)
            if command=='enable':
                old=await self.row(c,'automation_revisions',root['current_revision_id']);content=AutomationContent.model_validate(old['payload'])
                if not data.preview_sha256 or not data.preview_generated_at:raise StateError('PREVIEW_REQUIRED','启用前须确认准确预览',422)
                preview=await self.preview_on(c,uid,content,data.preview_generated_at)
                if preview['preview_sha256']!=data.preview_sha256:raise StateError('PREVIEW_CHANGED','预览已变化')
                if preview['next_occurrences'][0]<await self.now(c):raise StateError('PREVIEW_CHANGED','预览中的下次时间已过，请重新确认')
                rev=await self.insert_automation_revision(c,uid,did,content,opid,old['revision_number']+1,parent=old['id'],approved=True,target=preview['target'],key=key)
                values.update(state='enabled',state_reason=None,current_revision_id=rev['id'],next_scheduled_for_at=preview['next_occurrences'][0])
            else:
                values.update(state='paused' if command=='pause' else 'deleted',state_reason='user_'+command)
                if command=='delete':values['deleted_at']=sa.func.clock_timestamp()
            await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(**values))
            await self.audit(c,uid,'automation.'+command,'automation_definition',did,key=key,owner=uid,before=root['row_version'],after=root['row_version']+1)
            return await self.row(c,'automation_definitions',did)
        return await self.operation(uid,'automation.'+command,key,{'id':did,'data':data.model_dump(mode='json')},action)

    async def list_automations(self,uid):
        async with self.engine.connect() as c:
            await self.active_user(c,uid);t=self.t['automation_definitions']
            return [dict(x) for x in (await c.execute(sa.select(t).where(t.c.user_id==uid,t.c.state!='deleted').order_by(t.c.created_at.desc()).limit(200))).mappings()]

    async def get_automation(self,uid,did):
        async with self.engine.connect() as c:
            root=await self.owned(c,'automation_definitions',uid,did)
            return {'definition':root,'revision':await self.row(c,'automation_revisions',root['current_revision_id'])}

    async def lock_authorization(self,c,uid,revision,did):
        aid=revision['model_cost_authorization_id']
        if aid is None:
            if revision['lifetime_cost_limit']>0:raise StateError('MODEL_AUTHORIZATION_REQUIRED','需重新批准模型费用')
            return
        if self.authorization_lock:
            await self.authorization_lock(c,uid,aid,did);return
        grant=await self.owned(c,'model_cost_authorizations',uid,aid,lock=True);now=await self.now(c)
        if grant['state']!='active' or not grant['valid_from']<=now<grant['expires_at'] or str(grant.get('automation_definition_id'))!=str(did) or grant['authorized_payload'].get('automation_definition_id')!=str(did):
            raise StateError('MODEL_AUTHORIZATION_REQUIRED','费用授权已过期或不属于该计划')

    async def due_definition_ids(self,now,limit=100):
        if not 1<=limit<=100:raise ValueError('limit must be 1..100')
        async with self.engine.connect() as c:
            t=self.t['automation_definitions']
            return list((await c.execute(sa.select(t.c.id).where(t.c.state=='enabled',t.c.next_scheduled_for_at<=now).order_by(t.c.next_scheduled_for_at,t.c.id).limit(limit))).scalars())

    async def accept_due(self,did,now,run_factory,*,trigger_kind='scheduled',uid=None,expected_row_version=None,manual_key=None):
        """One due occurrence; factory atomically admits background run or raises.

        Global lock order is grant -> definition/occurrence -> scheduler -> run.
        No model call or external I/O is allowed inside run_factory.
        """
        did=UUID(str(did))
        async with self.engine.begin() as c:
            peek=await self.row(c,'automation_definitions',did);revision=await self.row(c,'automation_revisions',peek['current_revision_id'])
            if uid is not None and peek['user_id']!=uid:raise StateError('NOT_FOUND','计划不存在',404)
            authorization_problem=None
            try:await self.lock_authorization(c,peek['user_id'],revision,did)
            except StateError as exc:authorization_problem=exc.code
            root=await self.row(c,'automation_definitions',did,lock=True)
            if root['current_revision_id']!=revision['id']:raise StateError('VERSION_CONFLICT','计划已修改')
            await self.active_user(c,root['user_id'])
            if trigger_kind=='manual' and manual_key:
                o=self.t['automation_occurrences'];replay=await one(c,sa.select(o).where(o.c.definition_id==did,o.c.trigger_kind=='manual',o.c.input_manifest['manual_key'].astext==manual_key))
                if replay:return replay
            if root['state']!='enabled' and not (trigger_kind=='manual' and root['state']=='paused'):
                raise StateError('AUTOMATION_NOT_ENABLED','计划当前未启用')
            if authorization_problem:
                return await self.admission_blocked_on(c,root,authorization_problem)
            if revision['tzdb_version']!=self.tzdb_identity:
                await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(state='needs_action',state_reason='timezone_rules_changed',next_scheduled_for_at=None,row_version=root['row_version']+1))
                return {'state':'needs_action','reason':'timezone_rules_changed'}
            if not revision['consent_event_id']:raise StateError('CONSENT_REQUIRED','此计划尚未批准')
            content=AutomationContent.model_validate(revision['payload']);evaluated=root['evaluated_through_at'] or revision['effective_from_at']-timedelta(microseconds=1)
            if trigger_kind=='scheduled' and root['active_occurrence_id'] and (root['next_scheduled_for_at'] is None or root['next_scheduled_for_at']>now):
                active=await self.row(c,'automation_occurrences',root['active_occurrence_id'])
                if active['state'] in ('queued','running'):return active
            if trigger_kind=='manual':
                if not manual_key:raise StateError('INVALID_ARGUMENT','手动运行必须提供幂等键',422)
                # A stable transaction advisory key makes retry choose the same accepted occurrence.
                await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':canonical_hash([str(did),manual_key])})
                o=self.t['automation_occurrences'];existing=await one(c,sa.select(o).where(o.c.definition_id==did,o.c.trigger_kind=='manual',o.c.input_manifest['manual_key'].astext==manual_key))
                if existing:return existing
                scheduled_for=now
            else:
                scheduled_for=latest_due(content.schedule,evaluated,now)
                if scheduled_for is None:
                    future=scheduled_slots(content.schedule,now,limit=1)
                    await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(
                        evaluated_through_at=now,next_scheduled_for_at=future[0] if future else None,state='enabled' if future else 'completed',row_version=root['row_version']+1))
                    await self.audit(c,root['user_id'],'automation.misfire.skip','automation_definition',did,key='skip:'+str(did)+':'+now.isoformat(),owner=root['user_id'],
                        payload={'evaluated_from':evaluated.isoformat(),'evaluated_through':now.isoformat(),'policy':content.schedule.misfire_policy},service_principal='automation_scheduler')
                    return {'state':'skipped','reason':'misfire_policy'}
            if expected_row_version is not None:self.cas(root,expected_row_version,'row_version')
            o=self.t['automation_occurrences'];existing=await one(c,sa.select(o).where(o.c.definition_id==did,o.c.scheduled_for==scheduled_for))
            if existing:return existing
            if root['active_occurrence_id']:
                active=await self.row(c,'automation_occurrences',root['active_occurrence_id'])
                if active['state'] in ('queued','running'):
                    if trigger_kind=='manual':raise StateError('AUTOMATION_BUSY','上次任务仍在执行')
                    return await self.skip_overlap_on(c,root,revision,scheduled_for,now)
            try:target=await self.target_on(c,root['user_id'],content)
            except StateError as exc:
                return await self.admission_blocked_on(c,root,exc.code)
            oid,opid=uuid4(),uuid4();deadline=min(now+timedelta(seconds=content.execution_timeout_seconds),content.schedule.ends_at)
            if deadline<=now:raise StateError('RUN_DEADLINE_EXCEEDED','有效期已结束')
            manifest={'definition_id':str(did),'revision_id':str(revision['id']),'control_epoch':root['control_epoch'],
                'consent_event_id':str(revision['consent_event_id']),'target':target,'manual_key':manual_key,
                'accepted_at':now.isoformat(),'scheduled_for':scheduled_for.isoformat(),'effect_policy':'save_only'}
            trusted={'actor_type':'automation','actor_ref':did,'owner_user_id':root['user_id'],'conversation_id':root['conversation_id'],
                'task_id':root['task_id'],'operation_id':opid,'definition_id':did,'occurrence_id':oid,'consent_event_id':revision['consent_event_id'],
                'control_epoch':root['control_epoch'],'deadline_at':deadline,'effect_policy':'save_only','input_manifest':manifest,
                'requirement_revision_id':UUID(target['requirement_revision_id']) if target.get('requirement_revision_id') else None,
                'base_build_version_id':UUID(target['base_build_version_id']) if target.get('base_build_version_id') else None,
                'model_cost_authorization_id':revision['model_cost_authorization_id']}
            if content.intent_kind!='reminder' and run_factory is not None and hasattr(run_factory,'prepare_input_on'):
                prepared=await run_factory.prepare_input_on(c,trusted)
                if not isinstance(prepared,dict) or set(prepared)-{'agent_request','automation_build_target'}:
                    raise StateError('AUTOMATION_RUN_MISMATCH','自动运行准备输入无效',503)
                manifest.update(wire(prepared))
            opvalues={'id':opid,'user_id':root['user_id'],'operation_type':'automation.execute','input_hash':canonical_hash(manifest),
                'input_payload':manifest,'input_schema_version':'automation-operation-v1','state':'accepted'}
            if content.intent_kind!='reminder':
                opvalues.update(requirement_revision_id=trusted['requirement_revision_id'],base_build_version_id=trusted['base_build_version_id'])
            available=self.t['operations'].c
            for k,v in {'scope_kind':'task' if root['task_id'] else 'account','conversation_id':root['conversation_id'],'task_id':root['task_id'],
                        'actor_type':'automation','actor_ref':did,'effect_policy':'save_only'}.items():
                if k in available:opvalues[k]=v
            await c.execute(self.t['operations'].insert().values(**opvalues))
            await c.execute(o.insert().values(id=oid,definition_id=did,user_id=root['user_id'],scheduled_for=scheduled_for,revision_id=revision['id'],
                accepted_control_epoch=root['control_epoch'],consent_event_id=revision['consent_event_id'],trigger_kind=trigger_kind,
                local_schedule_label=scheduled_for.astimezone(__import__('zoneinfo').ZoneInfo(content.schedule.timezone)).isoformat(),fold=0,
                operation_id=opid,state='queued',input_manifest=manifest,input_sha256=canonical_hash(manifest),accepted_at=now,deadline_at=deadline))
            future=scheduled_slots(content.schedule,now,limit=1)
            await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(active_occurrence_id=oid,
                next_scheduled_for_at=future[0] if future else None,
                evaluated_through_at=now if trigger_kind=='scheduled' else root['evaluated_through_at'],row_version=root['row_version']+1))
            if content.intent_kind!='reminder':
                if run_factory is None:raise StateError('AUTOMATION_EXECUTOR_UNAVAILABLE','执行服务暂不可用',503)
                admitted=await run_factory(c,trusted);runid=admitted['run_id']
                run=await self.owned(c,'runs',root['user_id'],runid)
                if run['operation_id']!=opid or run['requirement_revision_id']!=trusted['requirement_revision_id'] or run['deadline_at']>deadline:
                    raise StateError('AUTOMATION_RUN_MISMATCH','自动运行受理不符合冻结输入',503)
                await c.execute(o.update().where(o.c.id==oid).values(run_id=runid))
                if content.skill:
                    scope=(await self.row(c,'skill_publications',content.skill.publication_id))['channel'] if content.skill.publication_id else 'personal'
                    await self.bind_skill_on(c,root['user_id'],runid,content.skill,origin='explicit_'+scope)
            occurrence=await self.row(c,'automation_occurrences',oid)
            if content.intent_kind=='reminder':
                await self.commit_report_on(c,occurrence,'reminder',content.instructions or content.name,{},now=now)
                return await self.row(c,'automation_occurrences',oid)
            return occurrence

    async def admission_blocked_on(self,c,root,reason):
        did=root['id'];key='automation-action:'+str(did)+':'+str(root['control_epoch'])+':'+reason
        await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==did).values(
            state='needs_action',state_reason=reason,next_scheduled_for_at=None,row_version=root['row_version']+1))
        await self.audit(c,root['user_id'],'automation.admission.block','automation_definition',did,key=key,owner=root['user_id'],reason=reason,service_principal='automation_scheduler')
        notes=self.t['notifications'];nid=uuid4()
        if not await one(c,sa.select(notes.c.id).where(notes.c.user_id==root['user_id'],notes.c.dedup_key==key)):
            await c.execute(notes.insert().values(id=nid,user_id=root['user_id'],definition_id=did,kind='action_required',dedup_key=key,
                payload={'summary':'此计划暂不能执行，请确认授权、任务和数据来源后重新启用。','reason_code':reason,'control_epoch':root['control_epoch']},state='pending'))
            await outbox(c,'notification.ready',nid,{'notification_id':str(nid),'delivery':'in_app'})
        return {'state':'needs_action','reason':reason}

    async def skip_overlap_on(self,c,root,revision,scheduled_for,now):
        oid,opid=uuid4(),uuid4();payload={'definition_id':str(root['id']),'scheduled_for':scheduled_for.isoformat(),'reason':'previous_occurrence_active'}
        await c.execute(self.t['operations'].insert().values(id=opid,user_id=root['user_id'],operation_type='automation.skip',input_hash=canonical_hash(payload),input_payload=payload,input_schema_version='automation-operation-v1',state='completed'))
        await c.execute(self.t['automation_occurrences'].insert().values(id=oid,definition_id=root['id'],user_id=root['user_id'],scheduled_for=scheduled_for,
            revision_id=revision['id'],accepted_control_epoch=root['control_epoch'],consent_event_id=revision['consent_event_id'],trigger_kind='scheduled',
            local_schedule_label=scheduled_for.isoformat(),operation_id=opid,state='skipped',reason_code='previous_occurrence_active',input_manifest=payload,
            input_sha256=canonical_hash(payload),accepted_at=now,deadline_at=now,finished_at=now))
        content=AutomationContent.model_validate(revision['payload']);future=scheduled_slots(content.schedule,now,limit=1)
        await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==root['id']).values(evaluated_through_at=now,
            next_scheduled_for_at=future[0] if future else None,row_version=root['row_version']+1))
        return await self.row(c,'automation_occurrences',oid)

    async def commit_report_on(self,c,occurrence,result_kind,summary,payload,*,now,candidate_build_version_id=None,evidence=None):
        root=await self.row(c,'automation_definitions',occurrence['definition_id'],lock=True)
        # Caller must hold root before occurrence, as in accept/finish.
        occurrence=await self.row(c,'automation_occurrences',occurrence['id'],lock=True)
        reports=self.t['automation_reports'];old=await one(c,sa.select(reports).where(reports.c.occurrence_id==occurrence['id']))
        if old:
            expected=canonical_hash({'kind':result_kind,'summary':summary,'payload':payload,'candidate':str(candidate_build_version_id) if candidate_build_version_id else None,'evidence':evidence or {}})
            if old['report_sha256']!=expected:raise StateError('REPORT_ALREADY_FROZEN','已有报告不能覆盖')
            return old
        if root['control_epoch']!=occurrence['accepted_control_epoch'] or root['current_revision_id']!=occurrence['revision_id'] or root['state'] not in ('enabled','paused') or (root['state']=='paused' and occurrence['trigger_kind']!='manual'):
            raise StateError('AUTOMATION_STALE','计划已暂停或修改，不发布旧执行结果')
        if occurrence['state'] not in ('queued','running') or (occurrence['deadline_at']<now and result_kind not in ('failed','blocked')):
            raise StateError('AUTOMATION_TERMINAL','执行已结束或超时')
        await self.active_user(c,root['user_id']);rev=await self.row(c,'automation_revisions',occurrence['revision_id'])
        if rev['consent_event_id']!=occurrence['consent_event_id']:raise StateError('CONSENT_REQUIRED','授权已改变')
        content=AutomationContent.model_validate(rev['payload'])
        try:target=await self.target_on(c,root['user_id'],content)
        except StateError as exc:
            target=occurrence['input_manifest']['target']
            result_kind='blocked';summary='此计划的任务或资料来源已变化，请确认后重新启用。'
            payload={'reason_code':exc.code};candidate_build_version_id=None;evidence={}
        if content.target.mode=='fixed_version' and target!=occurrence['input_manifest']['target']:
            raise StateError('TARGET_SCOPE','固定目标失效')
        if candidate_build_version_id:
            candidate=await self.owned(c,'build_versions',root['user_id'],candidate_build_version_id)
            if candidate['run_id']!=occurrence['run_id'] or candidate['operation_id']!=occurrence['operation_id']:
                raise StateError('TARGET_SCOPE','候选不属于此次运行')
        baseline=await one(c,sa.select(reports).where(reports.c.definition_id==root['id']).order_by(reports.c.generated_at.desc()).limit(1))
        rid=uuid4();digest=canonical_hash({'kind':result_kind,'summary':summary,'payload':payload,'candidate':str(candidate_build_version_id) if candidate_build_version_id else None,'evidence':evidence or {}})
        await c.execute(reports.insert().values(id=rid,occurrence_id=occurrence['id'],definition_id=root['id'],user_id=root['user_id'],result_kind=result_kind,
            public_summary=summary,result_payload=wire(payload),candidate_build_version_id=candidate_build_version_id,baseline_report_id=baseline['id'] if baseline else None,
            evidence_manifest=evidence or {},report_sha256=digest,generated_at=now,outdated_at_commit=target!=occurrence['input_manifest']['target']))
        terminal='no_change' if result_kind=='no_change' else 'succeeded' if result_kind in ('changed','reminder') else result_kind
        await c.execute(self.t['automation_occurrences'].update().where(self.t['automation_occurrences'].c.id==occurrence['id']).values(state=terminal,report_id=rid,finished_at=now))
        future=scheduled_slots(content.schedule,now,limit=1)
        state='needs_action' if result_kind in ('blocked','failed') else ('completed' if not future else root['state'])
        await c.execute(self.t['automation_definitions'].update().where(self.t['automation_definitions'].c.id==root['id'],self.t['automation_definitions'].c.active_occurrence_id==occurrence['id']).values(
            active_occurrence_id=None,state=state,state_reason=result_kind if state=='needs_action' else None,
            next_scheduled_for_at=future[0] if future and state=='enabled' else None,row_version=root['row_version']+1,updated_at=now))
        if occurrence['run_id'] is None:
            await c.execute(self.t['operations'].update().where(self.t['operations'].c.id==occurrence['operation_id']).values(state='completed',result_ref=rid,updated_at=now))
        if result_kind!='no_change' or not content.notification_policy.get('quiet_if_unchanged',True):
            nid=uuid4()
            await c.execute(self.t['notifications'].insert().values(id=nid,user_id=root['user_id'],definition_id=root['id'],occurrence_id=occurrence['id'],report_id=rid,
                kind='action_required' if result_kind in ('blocked','failed') else 'report_ready',dedup_key='automation-report:'+str(occurrence['id']),
                payload={'summary':summary,'control_epoch':root['control_epoch'],'effect_policy':'save_only'},state='pending'))
            await outbox(c,'notification.ready',nid,{'notification_id':str(nid),'delivery':'in_app'})
        return await self.row(c,'automation_reports',rid)

    async def finish_automation(self,occurrence_id,*,run_id,result_kind,summary,payload,candidate_build_version_id=None,evidence=None):
        if result_kind not in ('changed','no_change','blocked','failed'):raise StateError('INVALID_ARGUMENT','无效报告结果',422)
        async with self.engine.begin() as c:
            peek=await self.row(c,'automation_occurrences',occurrence_id)
            await self.row(c,'automation_definitions',peek['definition_id'],lock=True)
            occurrence=await self.row(c,'automation_occurrences',occurrence_id,lock=True)
            if occurrence['run_id']!=run_id or run_id is None:raise StateError('AUTOMATION_RUN_MISMATCH','报告运行身份不符',403)
            run=await self.row(c,'runs',run_id)
            if run['state'] not in ('succeeded','failed') or (result_kind in ('changed','no_change') and run['state']!='succeeded'):
                raise StateError('RUN_NOT_TERMINAL','需先完成准确运行')
            return await self.commit_report_on(c,occurrence,result_kind,summary,payload,now=await self.now(c),candidate_build_version_id=candidate_build_version_id,evidence=evidence)

    async def finish_price_watch(self,occurrence_id,*,run_id,source_id,observation=None,attempts_exhausted=False):
        """Internal adapter input; never accepts a browser-provided quote as truth."""
        async with self.engine.begin() as c:
            occurrence=await self.row(c,'automation_occurrences',occurrence_id)
            root=await self.row(c,'automation_definitions',occurrence['definition_id'],lock=True)
            occurrence=await self.row(c,'automation_occurrences',occurrence_id,lock=True)
            if occurrence['run_id']!=run_id or run_id is None:raise StateError('AUTOMATION_RUN_MISMATCH','报价运行身份不符',403)
            run=await self.row(c,'runs',run_id)
            if run['state'] not in ('succeeded','failed'):raise StateError('RUN_NOT_TERMINAL','请先完成报价读取')
            revision=await self.row(c,'automation_revisions',occurrence['revision_id']);content=AutomationContent.model_validate(revision['payload'])
            if content.intent_kind!='price_watch' or content.target.quote_source_id!=source_id:raise StateError('QUOTE_SOURCE_MISMATCH','报价源与计划不符',422)
            old=await one(c,sa.select(self.t['automation_reports']).where(self.t['automation_reports'].c.occurrence_id==occurrence_id))
            if old:
                if observation is not None and old['result_payload'].get('quote')!=QuoteObservation.model_validate(observation).model_dump(mode='json'):
                    raise StateError('REPORT_ALREADY_FROZEN','同次执行的报价已冻结')
                if observation is None and old['result_payload'].get('availability')!='unavailable':
                    raise StateError('REPORT_ALREADY_FROZEN','同次执行的报价已冻结')
                return old
            reports=self.t['automation_reports'];history=[dict(x) for x in (await c.execute(sa.select(reports).where(reports.c.definition_id==root['id']).order_by(reports.c.generated_at.desc()).limit(100))).mappings()]
            now=await self.now(c);last_quote=next((r['result_payload']['quote'] for r in history if r['result_payload'].get('quote')),None)
            already=[r['result_payload']['quote']['observation_id'] for r in history if r['result_payload'].get('quote')]
            last_notice=next((r['generated_at'] for r in history if r['result_kind']=='changed'),None)
            if observation is not None:
                current=QuoteObservation.model_validate(observation)
                if current.product_id!=content.target.product_id:raise StateError('QUOTE_NOT_COMPARABLE','报价型号与计划不同',422)
                changed=price_crossing(content.price_rule,last_quote,current,now,last_notified_at=last_notice,already_seen=already)
                result='changed' if changed else 'no_change';summary='当前报价已达到你设置的提醒条件。' if changed else '本次已获取新报价，尚未达到提醒条件。'
                payload={'quote':current.model_dump(mode='json'),'quote_source_id':str(source_id),'condition_crossed':changed,'availability':'available'}
            else:
                if not attempts_exhausted:raise StateError('QUOTE_RETRY_REQUIRED','本次读取尚未完成允许的重试')
                failures=0
                for report in history:
                    if report['result_payload'].get('availability')!='unavailable':break
                    failures+=1
                blocked=content.schedule.kind=='once' or failures>=2
                result='blocked' if blocked else 'no_change'
                summary='当前无法获取新报价，请确认报价来源后重新启用。' if blocked else '本次未能获取新报价，已保留上次记录。'
                payload={'availability':'unavailable','consecutive_unavailable':failures+1,'quote_source_id':str(source_id)}
            return await self.commit_report_on(c,occurrence,result,summary,payload,now=now,evidence={'source_id':str(source_id),'price_kind':'current_offer'})

    async def pending_notification_ids(self,limit=100):
        if not 1<=limit<=100:raise ValueError('limit must be 1..100')
        async with self.engine.connect() as c:
            t=self.t['notifications'];return list((await c.execute(sa.select(t.c.id).where(t.c.state=='pending').order_by(t.c.created_at,t.c.id).limit(limit))).scalars())

    async def process_notification(self,nid):
        """Bounded delivery primitive; no timer/worker or external notification."""
        async with self.engine.begin() as c:
            peek=await self.row(c,'notifications',nid)
            root=await self.row(c,'automation_definitions',peek['definition_id'],lock=True) if peek['definition_id'] else None
            note=await self.row(c,'notifications',nid,lock=True)
            if note['state']!='pending':return note
            user=await self.row(c,'users',note['user_id']);reason=None
            if user['status']!='active':reason='account_unavailable'
            manual=False
            if note['occurrence_id']:
                occurrence=await self.row(c,'automation_occurrences',note['occurrence_id']);manual=occurrence['trigger_kind']=='manual'
            if root and (root['state']=='deleted' or root['state']=='paused' and not manual or root['control_epoch']!=note['payload'].get('control_epoch')):reason='definition_changed'
            values={'state':'suppressed','suppressed_reason':reason} if reason else {'state':'available','delivered_at':sa.func.clock_timestamp()}
            await c.execute(self.t['notifications'].update().where(self.t['notifications'].c.id==nid).values(**values))
            return await self.row(c,'notifications',nid)

    async def reports(self,uid,did):
        async with self.engine.connect() as c:
            await self.active_user(c,uid)
            await self.owned(c,'automation_definitions',uid,did);t=self.t['automation_reports']
            rows=(await c.execute(sa.select(t).where(t.c.user_id==uid,t.c.definition_id==did).order_by(t.c.generated_at.desc()).limit(100))).mappings().all()
            return [await self.report_projection_on(c,uid,dict(row)) for row in rows]

    async def report_projection_on(self,c,uid,report):
        """Display only frozen occurrence references; recheck access before adding links.

        The current definition may have been edited since this report. It must
        never supply a historical target or expose raw actor/consent manifests.
        """
        occurrence=await self.owned(c,'automation_occurrences',uid,report['occurrence_id'])
        frozen=occurrence['input_manifest'].get('target',{})
        result={key:report[key] for key in ('id','public_summary','generated_at','result_kind','outdated_at_commit')}
        result.update(target=None,methods=[],candidate_build_version_id=None,current_build_version_id=None,current_build_version_number=None)
        # Quote fields are already validated by the trusted source adapter.
        payload=report.get('result_payload') or {}
        result['result_payload']={key:payload[key] for key in ('availability','condition_crossed') if key in payload}
        if payload.get('quote'):
            result['result_payload']['quote']={key:payload['quote'][key] for key in ('amount_minor','currency','observed_at','seller','package_key','price_kind') if key in payload['quote']}
        if frozen.get('target_mode')=='no_target':return result
        try:
            task=await self.owned(c,'conversation_tasks',uid,UUID(frozen['task_id']))
            conversation=await self.owned(c,'conversations',uid,UUID(frozen['conversation_id']))
            if task['conversation_id']!=conversation['id'] or task['state']=='archived' or conversation['state']!='active':
                raise StateError('NOT_FOUND','原任务不可访问',404)
            revision=await self.owned(c,'requirement_revisions',uid,UUID(frozen['requirement_revision_id']))
            if revision['requirement_id']!=task['requirement_id']:raise StateError('NOT_FOUND','原需求不可访问',404)

            async def build_version(key):
                version=await self.owned(c,'build_versions',uid,UUID(str(key)))
                build=await self.owned(c,'builds',uid,version['build_id'])
                if build['task_id']!=task['id'] or build['conversation_id']!=conversation['id'] or build['requirement_id']!=task['requirement_id']:
                    raise StateError('NOT_FOUND','配置不属于原任务',404)
                return version,build

            target={'conversation_id':conversation['id'],'task_id':task['id'],'task_title':task['title'],
                'requirement_revision_id':revision['id'],'requirement_version_number':revision['revision_number'],
                'build_version_id':None,'build_version_number':None}
            base,build=(await build_version(frozen['base_build_version_id'])) if frozen.get('base_build_version_id') else (None,None)
            if base:target.update(build_version_id=base['id'],build_version_number=base['version_number'])
            result['target']=target
            current_id=build['current_version_id'] if build else None
            if task['current_result_id']:
                current_result=await self.owned(c,'recommendation_results',uid,task['current_result_id'])
                if current_result['task_id']==task['id'] and current_result['conversation_id']==conversation['id']:
                    current_id=current_result['build_version_id']
            if current_id:
                current,_=await build_version(current_id)
                result.update(current_build_version_id=current['id'],current_build_version_number=current['version_number'])
            if report['candidate_build_version_id']:
                try:
                    candidate,_=await build_version(report['candidate_build_version_id'])
                    if candidate['run_id']==occurrence['run_id'] and candidate['operation_id']==occurrence['operation_id']:
                        result['candidate_build_version_id']=candidate['id']
                except StateError:
                    pass
        except (StateError,KeyError,ValueError):
            # Retain the report summary, never restore a removed private target.
            result.update(target=None,candidate_build_version_id=None,current_build_version_id=None,current_build_version_number=None)
        if frozen.get('skill'):
            try:
                ref=SkillRef.model_validate(frozen['skill'])
                content=await self.method_content_on(c,uid,ref,new_binding=False)
                revision=await self.row(c,'skill_revisions',ref.revision_id)
                result['methods']=[{'title':content['title'],'revision_number':revision['revision_number'],
                    'attribution':content.get('attribution','我的方法'),'available':True}]
            except StateError:
                result['methods']=[{'available':False}]
        result['candidate_unavailable']=bool(report['candidate_build_version_id'] and not result['candidate_build_version_id'])
        return result

    async def occurrences(self,uid,did):
        async with self.engine.connect() as c:
            await self.owned(c,'automation_definitions',uid,did);t=self.t['automation_occurrences']
            return [dict(x) for x in (await c.execute(sa.select(t).where(t.c.user_id==uid,t.c.definition_id==did).order_by(t.c.scheduled_for.desc()).limit(100))).mappings()]

    async def notifications(self,uid):
        async with self.engine.connect() as c:
            await self.active_user(c,uid);t=self.t['notifications']
            return [dict(x) for x in (await c.execute(sa.select(t).where(t.c.user_id==uid,t.c.state.in_(['available','read'])).order_by(t.c.created_at.desc()).limit(100))).mappings()]

    async def read_notification(self,uid,nid,key):
        async def action(c,opid):
            note=await self.owned(c,'notifications',uid,nid,lock=True)
            if note['state'] not in ('available','read'):raise StateError('NOT_FOUND','通知不可用',404)
            await c.execute(self.t['notifications'].update().where(self.t['notifications'].c.id==nid).values(state='read',read_at=sa.func.clock_timestamp()))
            return await self.row(c,'notifications',nid)
        return await self.operation(uid,'notification.read',key,{'id':nid},action)
