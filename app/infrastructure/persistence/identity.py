"""r13 identity transactions. PostgreSQL is authoritative; no model or index I/O here."""
from __future__ import annotations

from datetime import timedelta
from contextlib import asynccontextmanager
import json
from pathlib import Path
from uuid import UUID, uuid4

import sqlalchemy as sa

from app.domain.identity_contracts import (PreferenceFact, applicable_preference, fallback_title,
    preference_conflicts, restore_ssd_qualifier, scoped_soft_preferences, validate_title)
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.db import schema
from app.infrastructure.trace_context import new_run_checkpoint, public_checkpoint


def table(name):
    return schema.metadata.tables[name]


async def one(c, statement):
    row = (await c.execute(statement)).mappings().first()
    return dict(row) if row else None


async def owned(c, name, user_id, object_id, *, lock=False):
    t = table(name)
    query = sa.select(t).where(t.c.id == object_id, t.c.user_id == user_id)
    row = await one(c, query.with_for_update() if lock else query)
    if row is None:
        raise StateError('NOT_FOUND', '记录不存在', 404)
    return row


async def lock_key(c, value):
    await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'), {'key': canonical_hash(value)})


async def event(c, topic, object_id, payload):
    await c.execute(table('outbox_events').insert().values(id=uuid4(), topic=topic,
        aggregate_id=object_id, payload=payload, payload_schema_version='outbox-v1', state='pending',
        available_at=sa.func.clock_timestamp(), attempts=0, fencing_token=0))


async def user_message(c, user_id, message_id, conversation_id=None):
    row = await owned(c, 'messages', user_id, message_id)
    if row['role'] != 'user' or row.get('redacted_at') or conversation_id and row['conversation_id'] != conversation_id:
        raise StateError('INVALID_SOURCE', '请使用本人当前会话的有效用户消息', 422)
    return row


def message_text(row):
    body = row.get('body') or {}
    return body.get('text', '') if isinstance(body, dict) else ''


def public_fact(row):
    fields = ('source_text', 'statement', 'source_language', 'scope_kind', 'domain_key',
        'target_categories', 'applicability', 'polarity', 'strength', 'normalized_conditions',
        'normalization_version', 'parser_identity', 'exception_of_preference_id', 'exception_of_revision_id')
    return restore_ssd_qualifier(dict(id=str(row['preference_id']), revision_id=str(row['id']),
        **{key: row.get(key) for key in fields}))


async def active_facts(c, user_id):
    p, r = table('user_preferences'), table('user_preference_revisions')
    rows = (await c.execute(sa.select(r).join(p, sa.and_(p.c.id == r.c.preference_id,
        p.c.user_id == r.c.user_id, p.c.current_revision_id == r.c.id)).where(
        p.c.user_id == user_id, p.c.state == 'active', r.c.redacted_at.is_(None)).order_by(r.c.created_at, r.c.id))).mappings()
    return [public_fact(dict(row)) for row in rows]


async def validate_task_exceptions_on(c, user_id, conversation_id, exceptions):
    """Call inside the requirement transaction, after verifying its task/conversation owner."""
    checked = []
    for raw in exceptions:
        item = raw.model_dump(mode='json') if hasattr(raw, 'model_dump') else dict(raw)
        p = await owned(c, 'user_preferences', user_id, UUID(str(item['preference_id'])))
        if p['state'] != 'active' or str(p['current_revision_id']) != str(item['revision_id']):
            raise StateError('PREFERENCE_VERSION_CONFLICT', '偏好已变化，请重新确认本次例外')
        r = await owned(c, 'user_preference_revisions', user_id, p['current_revision_id'])
        if r['strength'] != 'required' or r.get('redacted_at'):
            raise StateError('INVALID_ARGUMENT', '本次例外必须引用生效的必需偏好', 422)
        msg = await user_message(c, user_id, UUID(str(item['source_message_id'])), conversation_id)
        # Approval must be explicit in the trusted requirement contract and tied to an original span.
        if item.get('explicit_override') is not True or not item.get('source_text') or item['source_text'] not in message_text(msg):
            raise StateError('EXPLICIT_APPROVAL_REQUIRED', '请明确确认本次例外及其原话', 422)
        checked.append(item)
    return checked


class PostgresIdentityStore:
    def __init__(self, engine, commit_guard=None, scheduler=None):
        self.engine = engine
        self.commit_guard = commit_guard
        self.scheduler = scheduler

    async def guard_on(self, c, context):
        if context is not None:
            if context.actor_type != 'human' or context.effect_policy != 'apply_current':
                raise StateError('WRITE_NOT_AUTHORIZED', '后台研究或自动报告不能修改用户长期偏好')
            if self.commit_guard is None:
                raise StateError('WRITE_NOT_AUTHORIZED', '运行写入尚未接入可信资格校验')
            await self.commit_guard(c, context)

    @asynccontextmanager
    async def transaction(self, connection=None):
        if connection is not None:
            yield connection
        else:
            async with self.engine.begin() as c:
                yield c

    async def _operation(self, c, user_id, kind, payload, *, conversation_id=None, task_id=None, source_message_id=None,
            requirement_revision_id=None, base_build_version_id=None, budget_group_revision_id=None):
        operation_id = uuid4()
        await c.execute(table('operations').insert().values(id=operation_id, user_id=user_id,
            operation_type=kind, input_hash=canonical_hash(payload), input_payload=payload,
            input_schema_version='identity-operation-v1', state='accepted',
            scope_kind='task' if task_id else 'conversation' if conversation_id else 'account',
            conversation_id=conversation_id, task_id=task_id, source_message_id=source_message_id,
            requirement_revision_id=requirement_revision_id, base_build_version_id=base_build_version_id,
            budget_group_revision_id=budget_group_revision_id,
            actor_type='human', effect_policy='apply_current'))
        return operation_id

    async def prepare_operation(self, user_id, kind, payload, source_message_id=None, idempotency_key=None, *, context=None):
        async with self.engine.begin() as c:
            key = idempotency_key or canonical_hash(payload)
            await lock_key(c, [str(user_id), kind, key])
            idem = table('idempotency_records')
            previous = await one(c, sa.select(idem).where(idem.c.user_id == user_id,
                idem.c.operation_type == kind, idem.c.idempotency_key == key))
            if previous:
                if previous['input_hash'] != canonical_hash(payload):
                    raise StateError('IDEMPOTENCY_CONFLICT', '幂等键对应不同偏好输入')
                return {'operation_id': previous['operation_id'], 'replay': previous['response_body'], 'pending': previous['response_body'] is None}
            conversation_id, task_id = None, None
            if source_message_id:
                msg = await user_message(c, user_id, source_message_id)
                conversation_id=msg['conversation_id']
                if payload.get('source_text', '') not in message_text(msg):
                    raise StateError('INVALID_SOURCE', '偏好原话不在来源消息中', 422)
            else:
                if not await one(c, sa.select(table('users').c.id).where(table('users').c.id == user_id)):
                    raise StateError('NOT_FOUND', '用户不存在', 404)
            if 'expected_profile_revision' in payload:
                version = (await c.execute(sa.select(table('users').c.preference_profile_revision).where(table('users').c.id == user_id))).scalar_one()
                if version != payload['expected_profile_revision']:
                    raise StateError('PREFERENCE_VERSION_CONFLICT', '偏好已变化，请刷新后保存')
            if context is not None:
                if context.user_id!=user_id or context.conversation_id!=conversation_id or context.source_message_id!=source_message_id:
                    raise StateError('INVALID_SOURCE', '运行与偏好来源范围不匹配', 422)
                await self.guard_on(c,context)
                task_id=context.task_id
            operation_id = await self._operation(c, user_id, kind, payload, source_message_id=source_message_id,
                conversation_id=conversation_id,task_id=task_id)
            await c.execute(idem.insert().values(id=uuid4(), user_id=user_id, operation_type=kind,
                idempotency_key=key, input_hash=canonical_hash(payload), operation_id=operation_id,
                expires_at=sa.func.clock_timestamp() + sa.text("interval '7 days'")))
            return {'operation_id': operation_id, 'replay': None, 'pending': False}

    async def finish_operation(self, user_id, operation_id, response):
        async with self.engine.begin() as c:
            await owned(c, 'operations', user_id, operation_id, lock=True)
            await self._finish_on(c, user_id, operation_id, response)

    async def _finish_on(self, c, user_id, operation_id, response):
        await c.execute(table('operations').update().where(table('operations').c.id == operation_id,
            table('operations').c.user_id == user_id).values(state='completed'))
        idem = table('idempotency_records')
        await c.execute(idem.update().where(idem.c.operation_id == operation_id, idem.c.user_id == user_id).values(
            response_status=200, response_body=json.loads(json.dumps(response, default=str))))

    async def first_send(self, user_id, request, idempotency_key):
        payload = request.model_dump(mode='json')
        first = request.first_message
        async with self.engine.begin() as c:
            await lock_key(c, [str(user_id), 'first_send', first.client_message_id])
            t = table('conversations')
            old = await one(c, sa.select(t).where(t.c.user_id == user_id,
                t.c.first_client_message_id == first.client_message_id))
            if old:
                msg = await user_message(c, user_id, old['first_message_id'], old['id'])
                if message_text(msg) != first.text:
                    raise StateError('IDEMPOTENCY_CONFLICT', '首条消息标识已对应其他内容')
                op = await one(c, sa.select(table('operations')).where(table('operations').c.user_id == user_id,
                    table('operations').c.operation_type == 'conversation.first_send',
                    table('operations').c.source_message_id == msg['id']))
                return {'conversation': old, 'message': msg, 'operation_id': op['id']}
            idem = table('idempotency_records')
            await lock_key(c, [str(user_id), 'conversation.first_send', idempotency_key])
            duplicate = await one(c, sa.select(idem).where(idem.c.user_id == user_id,
                idem.c.operation_type == 'conversation.first_send', idem.c.idempotency_key == idempotency_key))
            if duplicate:
                raise StateError('IDEMPOTENCY_CONFLICT', '幂等键已用于其他首条消息')
            cid, mid = uuid4(), uuid4()
            conv = await one(c, t.insert().values(id=cid, user_id=user_id, title=fallback_title(first.text),
                first_message_id=mid, first_client_message_id=first.client_message_id,
                title_source_message_id=mid, title_source='fallback', title_status='fallback', title_revision=1,
                state='active').returning(t))
            m = table('messages')
            msg = await one(c, m.insert().values(id=mid, user_id=user_id, conversation_id=cid,
                sequence=1, role='user', body={'text': first.text}, body_schema_version='message-v1',
                client_message_id=first.client_message_id).returning(m))
            opid = await self._operation(c, user_id, 'conversation.first_send', payload,
                conversation_id=cid, source_message_id=mid)
            result = {'conversation': conv, 'message': msg, 'operation_id': opid}
            await c.execute(idem.insert().values(id=uuid4(), user_id=user_id,
                operation_type='conversation.first_send', idempotency_key=idempotency_key,
                input_hash=canonical_hash(payload), operation_id=opid, response_status=201,
                response_body=json.loads(json.dumps(result, default=str)),
                expires_at=sa.func.clock_timestamp() + sa.text("interval '7 days'")))
            await event(c, 'conversation.first_message', cid,
                {'conversation_id': str(cid), 'message_id': str(mid), 'operation_id': str(opid)})
            return result

    async def prepare_title(self, user_id, conversation_id, source_message_id):
        async with self.engine.begin() as c:
            conv = await owned(c, 'conversations', user_id, conversation_id, lock=True)
            if conv['state'] != 'active':
                return None
            msg = await user_message(c, user_id, source_message_id, conversation_id)
            if conv['title_source'] == 'user' or conv['title_status'] == 'pending':
                return None
            if conv['title_status'] == 'ready' and conv['title'] != '新对话':
                return None
            if source_message_id != conv['title_source_message_id'] and conv['title'] != '新对话':
                return None
            payload = {'source_message_id': str(source_message_id), 'text': message_text(msg),
                'expected_title_revision': conv['title_revision']}
            opid = await self._operation(c, user_id, 'conversation.title', payload,
                conversation_id=conversation_id, source_message_id=source_message_id)
            digest = canonical_hash(payload)
            await c.execute(table('conversations').update().where(table('conversations').c.id == conversation_id).values(
                title_status='pending', title_source_message_id=source_message_id,
                title_generation_operation_id=opid, title_input_hash=digest))
            return dict(operation_id=opid, conversation_id=conversation_id, source_message_id=source_message_id,
                expected_title_revision=conv['title_revision'], input_hash=digest, text=payload['text'])

    async def complete_title(self, user_id, identity, title, *, model_succeeded=True):
        title = validate_title(title)
        async with self.engine.begin() as c:
            t = table('conversations')
            result = await one(c, t.update().where(t.c.id == identity['conversation_id'], t.c.user_id == user_id,
                t.c.state == 'active',
                t.c.title_revision == identity['expected_title_revision'], t.c.title_source != 'user',
                t.c.title_generation_operation_id == identity['operation_id'],
                t.c.title_source_message_id == identity['source_message_id'], t.c.title_input_hash == identity['input_hash']).values(
                title=title, title_source='model' if model_succeeded else 'fallback',
                title_status='ready' if model_succeeded else 'fallback', title_revision=t.c.title_revision + 1,
                updated_at=sa.func.clock_timestamp()).returning(t))
            op = table('operations')
            await c.execute(op.update().where(op.c.id == identity['operation_id'], op.c.user_id == user_id).values(
                state='completed' if model_succeeded else 'failed', updated_at=sa.func.clock_timestamp()))
            return result

    async def rename_title(self, user_id, conversation_id, request):
        async with self.engine.begin() as c:
            t = table('conversations')
            row = await one(c, t.update().where(t.c.id == conversation_id, t.c.user_id == user_id,
                t.c.state == 'active',
                t.c.title_revision == request.expected_title_revision).values(title=validate_title(request.title),
                title_source='user', title_status='ready', title_revision=t.c.title_revision + 1,
                updated_at=sa.func.clock_timestamp()).returning(t))
            if not row:
                await owned(c, 'conversations', user_id, conversation_id)
                raise StateError('VERSION_CONFLICT', '会话标题已变化')
            return row

    async def repair_default_titles(self, user_id):
        """Explicit one-off repair; never model I/O or a message-time mutation."""
        repaired=[]
        async with self.engine.begin() as c:
            t,m=table('conversations'),table('messages')
            rows=(await c.execute(sa.select(t).where(t.c.user_id==user_id,t.c.state=='active',
                t.c.title=='新对话',t.c.title_source!='user').order_by(t.c.id).with_for_update())).mappings().all()
            for row in rows:
                usable=sa.and_(m.c.conversation_id==row['id'],m.c.user_id==user_id,
                    m.c.role=='user',m.c.redacted_at.is_(None))
                source=await one(c,sa.select(m).where(usable,m.c.id==row['title_source_message_id'])) if row['title_source_message_id'] else None
                if source is None or not message_text(source).strip():
                    candidates=(await c.execute(sa.select(m).where(usable).order_by(m.c.sequence,m.c.id))).mappings()
                    source=next((dict(candidate) for candidate in candidates if message_text(candidate).strip()),None)
                if source is None:continue
                result=await one(c,t.update().where(t.c.id==row['id'],t.c.user_id==user_id,
                    t.c.state=='active',t.c.title=='新对话',t.c.title_source!='user',
                    t.c.title_revision==row['title_revision']).values(title=fallback_title(message_text(source)),
                        title_source='fallback',title_status='ready',title_source_message_id=source['id'],
                        title_revision=t.c.title_revision+1).returning(t.c.id,t.c.title))
                if result:repaired.append(result)
        return repaired

    async def list_preferences(self, user_id, *, state='active', domain_key=None, limit=100, offset=0):
        if state not in {'active', 'paused', 'revoked', 'all'} or type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise StateError('INVALID_ARGUMENT', '无效的偏好列表条件', 422)
        async with self.engine.connect() as c:
            user = await one(c, sa.select(table('users')).where(table('users').c.id == user_id))
            if not user:
                raise StateError('NOT_FOUND', '用户不存在', 404)
            p, r = table('user_preferences'), table('user_preference_revisions')
            q = sa.select(r, p.c.state.label('root_state')).join(p, sa.and_(p.c.id == r.c.preference_id,
                p.c.current_revision_id == r.c.id, p.c.user_id == r.c.user_id)).where(
                p.c.user_id == user_id, r.c.redacted_at.is_(None))
            if state != 'all':
                q = q.where(p.c.state == state)
            if domain_key:
                q = q.where(sa.or_(r.c.scope_kind == 'global', r.c.domain_key == domain_key))
            rows = (await c.execute(q.order_by(p.c.created_at, p.c.id).limit(limit).offset(offset))).mappings()
            return {'profile_revision': user['preference_profile_revision'],
                'preferences': [dict(public_fact(dict(row)), state=row['root_state']) for row in rows]}

    async def _profile(self, c, user_id, expected):
        u = table('users')
        row = await one(c, sa.select(u).where(u.c.id == user_id).with_for_update())
        if not row:
            raise StateError('NOT_FOUND', '用户不存在', 404)
        if row['preference_profile_revision'] != expected:
            raise StateError('PREFERENCE_VERSION_CONFLICT', '长期偏好已变化，请刷新后确认')
        return row

    async def _validate_scope(self, c, fact):
        if fact.scope_kind == 'domain':
            t, publication = table('capability_entries'), table('capability_publications')
            if not await one(c, sa.select(t.c.id).join(publication,t.c.publication_id==publication.c.id).where(
                    t.c.domain_key == fact.domain_key,publication.c.state=='active').limit(1)):
                raise StateError('UNKNOWN_DOMAIN', '请选择已登记的适用品类', 422)
        if fact.target_categories:
            from app.domain.read_contracts import CATEGORIES
            products=table('products')
            actual=set((await c.execute(sa.select(products.c.category).where(products.c.category.in_(fact.target_categories)).distinct())).scalars())
            if set(fact.target_categories)-set(CATEGORIES)-actual:
                raise StateError('UNKNOWN_CATEGORY','请选择已登记的准确商品类别，或仅保存领域范围',422)
        ids=set()
        for condition in fact.normalized_conditions or []:
            if condition.attribute.endswith('manufacturer_id'):
                ids.update(UUID(str(v)) for v in (condition.value if isinstance(condition.value,list) else [condition.value]))
        if ids:
            manufacturers=table('manufacturers')
            found=set((await c.execute(sa.select(manufacturers.c.id).where(manufacturers.c.id.in_(ids)))).scalars())
            if found!=ids:
                raise StateError('ENTITY_CONFIRMATION_REQUIRED','请先确认准确厂商身份，不能将未知品牌编译成确定条件',422)
        if any(x.attribute == 'layout' for x in fact.normalized_conditions or []):
            if fact.scope_kind != 'domain' or 'keyboard' not in fact.domain_key:
                raise StateError('PREFERENCE_SCOPE_MISMATCH', '键盘布局偏好应放在键盘范围，请确认', 422)

    async def preference_conflict_facts(self, user_id):
        async with self.engine.begin() as c:
            u = table('users')
            row = await one(c, sa.select(u).where(u.c.id == user_id).with_for_update(read=True))
            if not row:
                raise StateError('NOT_FOUND', '用户不存在', 404)
            return {'profile_revision': row['preference_profile_revision'], 'preferences': await active_facts(c, user_id)}

    async def save_preference(self, user_id, request, fact, operation_id, *, connection=None, finish=True, context=None):
        fact = PreferenceFact.model_validate(fact.model_dump(mode='json') if hasattr(fact,'model_dump') else fact)
        async with self.transaction(connection) as c:
            await self.guard_on(c, context)
            await self._profile(c, user_id, request.expected_profile_revision)
            op = await owned(c, 'operations', user_id, operation_id, lock=True)
            if op['state'] != 'accepted' or op['operation_type'] != 'preference.extract':
                raise StateError('INVALID_SOURCE', '偏好保存操作已失效', 422)
            if op['input_payload'].get('source_text') != request.source_text:
                raise StateError('INVALID_SOURCE', '保存操作与原话不一致', 422)
            if fact.source_text not in request.source_text:
                raise StateError('INVALID_SOURCE', '提炼必须保留连续原话', 422)
            if request.source_message_id:
                msg = await user_message(c, user_id, request.source_message_id)
                if request.source_text not in message_text(msg):
                    raise StateError('INVALID_SOURCE', '保存原话与消息不一致', 422)
            await self._validate_scope(c, fact)
            existing = await active_facts(c, user_id)
            raw = fact.model_dump(mode='json')
            compare = {k: v for k, v in raw.items() if k not in {'source_text', 'parser_identity'}}
            for old in existing:
                if canonical_hash({k: old.get(k) for k in compare}) == canonical_hash(compare):
                    response = {'state': 'unchanged', 'preference': old, 'profile_revision': request.expected_profile_revision}
                    if finish:
                        await self._finish_on(c, user_id, operation_id, response)
                    return response
            excluded = str(request.replace_preference_id) if request.replace_preference_id else None
            conflicts = preference_conflicts(raw, [p for p in existing if p['id'] != excluded])
            if conflicts:
                response = {'state': 'conflict', 'conflicts': conflicts, 'proposal': raw,
                    'profile_revision': request.expected_profile_revision}
                if finish:
                    await self._finish_on(c, user_id, operation_id, response)
                return response
            p, r = table('user_preferences'), table('user_preference_revisions')
            old = None
            if request.replace_preference_id:
                old = await owned(c, 'user_preferences', user_id, request.replace_preference_id, lock=True)
                if old['current_revision_id'] != request.expected_revision_id:
                    raise StateError('PREFERENCE_VERSION_CONFLICT', '待替换偏好的版本已变化')
            elif request.expected_revision_id:
                raise StateError('INVALID_ARGUMENT', '替换偏好需提供偏好身份', 422)
            if fact.exception_of_preference_id:
                exception = await owned(c, 'user_preferences', user_id, fact.exception_of_preference_id)
                if exception['state'] != 'active' or exception['current_revision_id'] != fact.exception_of_revision_id:
                    raise StateError('PREFERENCE_VERSION_CONFLICT', '偏好例外引用的生效版本已变化')
            pid, rid = (old['id'] if old else uuid4()), uuid4()
            number = old['version_number'] + 1 if old else 1
            if not old:
                await c.execute(p.insert().values(id=pid, user_id=user_id, preference_key=None, value={},
                    schema_version='preference-v2', version_number=1, state='active'))
            await c.execute(r.insert().values(id=rid, preference_id=pid, user_id=user_id,
                revision_number=number, source_kind='message' if request.source_message_id else 'page',
                source_message_id=request.source_message_id, source_operation_id=operation_id, **raw))
            await c.execute(p.update().where(p.c.id == pid).values(current_revision_id=rid,
                version_number=number, state='active', updated_at=sa.func.clock_timestamp()))
            await c.execute(table('users').update().where(table('users').c.id == user_id).values(
                preference_profile_revision=request.expected_profile_revision + 1))
            await c.execute(table('user_preference_events').insert().values(id=uuid4(), user_id=user_id,
                preference_id=pid, event_type='resolve_conflict' if old else 'create',
                previous_revision_id=old['current_revision_id'] if old else None, new_revision_id=rid,
                operation_id=operation_id, source_message_id=request.source_message_id,
                source_hash=canonical_hash(request.source_text)))
            await event(c, 'preference.index.upsert', pid, {'user_id': str(user_id), 'preference_id': str(pid),
                'revision_id': str(rid), 'profile_revision': request.expected_profile_revision + 1})
            response = {'state': 'saved', 'preference': dict(id=str(pid), revision_id=str(rid), **raw),
                'profile_revision': request.expected_profile_revision + 1}
            if finish:
                await c.execute(table('operations').update().where(table('operations').c.id == operation_id).values(result_ref=pid))
                await self._finish_on(c, user_id, operation_id, response)
            return response

    async def save_preferences(self, user_id, request, facts, operation_id, *, context=None):
        async with self.engine.begin() as c:
            await self.guard_on(c, context)
            await self._profile(c, user_id, request.expected_profile_revision)
            savepoint = await c.begin_nested()
            results, profile = [], request.expected_profile_revision
            for fact in facts:
                current = request.model_copy(update={'expected_profile_revision': profile, 'facts': None, 'fact': fact})
                result = await self.save_preference(user_id, current, fact, operation_id, connection=c, finish=False)
                if result['state'] == 'conflict':
                    await savepoint.rollback()
                    response = dict(result, profile_revision=request.expected_profile_revision)
                    await self._finish_on(c, user_id, operation_id, response)
                    return response
                results.append(result['preference'])
                profile = result['profile_revision']
            await savepoint.commit()
            response = {'state': 'saved', 'preferences': results, 'profile_revision': profile}
            await self._finish_on(c, user_id, operation_id, response)
            return response

    async def control_preference(self, user_id, preference_id, request, *, idempotency_key=None, context=None):
        async with self.engine.begin() as c:
            payload = dict(request.model_dump(mode='json'), preference_id=str(preference_id))
            key = idempotency_key or canonical_hash(payload)
            await lock_key(c, [str(user_id), 'preference.control', key])
            idem = table('idempotency_records')
            prior = await one(c, sa.select(idem).where(idem.c.user_id == user_id,
                idem.c.operation_type == 'preference.control', idem.c.idempotency_key == key))
            if prior:
                if prior['input_hash'] != canonical_hash(payload):
                    raise StateError('IDEMPOTENCY_CONFLICT', '偏好操作幂等键对应不同输入')
                return prior['response_body']
            await self.guard_on(c, context)
            await self._profile(c, user_id, request.expected_profile_revision)
            p, r = table('user_preferences'), table('user_preference_revisions')
            old = await owned(c, 'user_preferences', user_id, preference_id, lock=True)
            if old['current_revision_id'] != request.expected_revision_id:
                raise StateError('PREFERENCE_VERSION_CONFLICT', '偏好版本已变化')
            revision = await owned(c, 'user_preference_revisions', user_id, request.expected_revision_id)
            if revision.get('redacted_at'):
                raise StateError('STATE_CONFLICT', '已删除的偏好不能恢复')
            state = {'pause': 'paused', 'resume': 'active', 'revoke': 'revoked', 'delete': 'revoked'}[request.action]
            opid = await self._operation(c, user_id, 'preference.' + request.action,
                {'preference_id': str(preference_id), 'revision_id': str(request.expected_revision_id)},
                conversation_id=context.conversation_id if context else None,
                task_id=context.task_id if context else None,
                source_message_id=context.source_message_id if context else None)
            await c.execute(idem.insert().values(id=uuid4(), user_id=user_id,
                operation_type='preference.control', idempotency_key=key, input_hash=canonical_hash(payload),
                operation_id=opid, expires_at=sa.func.clock_timestamp() + sa.text("interval '7 days'")))
            await c.execute(p.update().where(p.c.id == preference_id).values(state=state,
                value={} if request.action == 'delete' else old['value'], updated_at=sa.func.clock_timestamp()))
            if request.action == 'delete':
                await c.execute(r.update().where(r.c.preference_id == preference_id, r.c.user_id == user_id,
                    r.c.redacted_at.is_(None)).values(source_text=None, statement=None, normalized_conditions=None,
                    parser_identity={}, redacted_at=sa.func.clock_timestamp()))
                # Remove extraction-operation copies as well as indexed derivatives; audit keeps hashes and IDs.
                ops = table('operations')
                await c.execute(ops.update().where(ops.c.user_id == user_id,
                    ops.c.id.in_(sa.select(r.c.source_operation_id).where(r.c.preference_id == preference_id))).values(input_payload={'redacted': True}))
                idem = table('idempotency_records')
                await c.execute(idem.update().where(idem.c.user_id == user_id,
                    idem.c.operation_id.in_(sa.select(r.c.source_operation_id).where(r.c.preference_id == preference_id))).values(response_body={'state': 'deleted'}))
            await c.execute(table('users').update().where(table('users').c.id == user_id).values(
                preference_profile_revision=request.expected_profile_revision + 1))
            await c.execute(table('user_preference_events').insert().values(id=uuid4(), user_id=user_id,
                preference_id=preference_id, event_type=request.action, previous_revision_id=request.expected_revision_id,
                new_revision_id=request.expected_revision_id, operation_id=opid,
                source_message_id=context.source_message_id if context else None,
                source_hash=canonical_hash([str(preference_id), request.action])))
            await c.execute(table('operations').update().where(table('operations').c.id == opid).values(state='completed'))
            await event(c, 'preference.index.upsert' if state == 'active' else 'preference.index.delete', preference_id,
                {'user_id': str(user_id), 'preference_id': str(preference_id), 'revision_id': str(request.expected_revision_id),
                 'profile_revision': request.expected_profile_revision + 1})
            response = {'state': state, 'profile_revision': request.expected_profile_revision + 1}
            await self._finish_on(c, user_id, opid, response)
            return response

    async def snapshot_preferences(self, user_id, *, domain_key, category=None, recipient='self', usage=None, exceptions=()):
        async with self.engine.begin() as c:
            # A user-row share lock yields one profile and its complete current facts atomically.
            u = table('users')
            row = await one(c, sa.select(u).where(u.c.id == user_id).with_for_update(read=True))
            if not row:
                raise StateError('NOT_FOUND', '用户不存在', 404)
            checked = []
            for raw in exceptions:
                item = raw.model_dump(mode='json') if hasattr(raw, 'model_dump') else dict(raw)
                msg = await user_message(c, user_id, UUID(str(item['source_message_id'])))
                checked += await validate_task_exceptions_on(c, user_id, msg['conversation_id'], [item])
            excluded = {(str(e['preference_id']), str(e['revision_id'])) for e in checked}
            facts = [f for f in await active_facts(c, user_id) if applicable_preference(f,
                domain_key=domain_key, category=category, recipient=recipient, usage=usage)]
            soft = [f for f in facts if f['strength'] == 'soft']
            return {'profile_revision': row['preference_profile_revision'],
                'required': [f for f in facts if f['strength'] == 'required' and (f['id'], f['revision_id']) not in excluded],
                'soft': scoped_soft_preferences(soft) if category else soft, 'applied_exceptions': checked,
                'index_status': 'postgres_complete'}

    async def assert_profile_version(self, user_id, expected, connection=None):
        async def check(c):
            row = await one(c, sa.select(table('users').c.preference_profile_revision).where(table('users').c.id == user_id).with_for_update(read=True))
            if not row or str(row['preference_profile_revision']) != str(expected):
                raise StateError('PREFERENCE_VERSION_CONFLICT', '偏好已更新，请重新计算结果')
        if connection is not None:
            return await check(connection)
        async with self.engine.begin() as c:
            return await check(c)

    async def validate_task_exceptions(self, user_id, task_id, source_message_id, exceptions):
        async with self.engine.begin() as c:
            task = await owned(c, 'conversation_tasks', user_id, task_id)
            await user_message(c, user_id, source_message_id, task['conversation_id'])
            return await validate_task_exceptions_on(c, user_id, task['conversation_id'], exceptions)

    async def continue_run(self, user_id, conversation_id, request, idempotency_key, *, deadline_seconds):
        async with self.engine.begin() as c:
            await lock_key(c, [str(user_id), str(request.task_id), str(request.source_message_id), 'continue'])
            await lock_key(c, [str(user_id), 'continue', idempotency_key])
            idem = table('idempotency_records')
            request_hash = canonical_hash(dict(request.model_dump(mode='json'), conversation_id=str(conversation_id)))
            prior = await one(c, sa.select(idem).where(idem.c.user_id == user_id,
                idem.c.operation_type == 'continue', idem.c.idempotency_key == idempotency_key))
            if prior:
                if prior['input_hash'] != request_hash:
                    raise StateError('IDEMPOTENCY_CONFLICT', '继续操作幂等键对应不同输入')
                return prior['response_body']
            # Business-message replay is independent of queue capacity and HTTP key.
            operations=table('operations')
            replay_operation=await one(c,sa.select(operations).where(operations.c.user_id==user_id,
                operations.c.conversation_id==conversation_id,operations.c.task_id==request.task_id,
                operations.c.operation_type=='continue',operations.c.source_message_id==request.source_message_id))
            if replay_operation:
                if request.from_run_id and str(replay_operation['input_payload'].get('from_run_id'))!=str(request.from_run_id):
                    raise StateError('IDEMPOTENCY_CONFLICT','继续消息已对应另一来源')
                return {'state':'accepted','run':await one(c,sa.select(table('runs')).where(table('runs').c.operation_id==replay_operation['id']))}
            candidates=sa.select(table('runs')).where(table('runs').c.user_id==user_id,
                table('runs').c.conversation_id==conversation_id,table('runs').c.task_id==request.task_id)
            if request.from_run_id:candidates=candidates.where(table('runs').c.id==request.from_run_id)
            peek=await one(c,candidates.order_by(table('runs').c.created_at.desc()).limit(1))
            admission_pool=None
            if self.scheduler is not None and peek and peek['state'] in {'failed','cancelled'}:
                admission_pool=await self.scheduler.check_capacity_on(c,user_id)
            task = await owned(c, 'conversation_tasks', user_id, request.task_id, lock=True)
            conv = await owned(c, 'conversations', user_id, conversation_id)
            if conv['state'] != 'active' or task['state'] == 'archived':
                raise StateError('STATE_CONFLICT', '已归档的会话或任务不能继续执行')
            if task['conversation_id'] != conversation_id or not task.get('requirement_id'):
                raise StateError('INVALID_ARGUMENT', '请选择当前会话中已有需求的任务', 422)
            await user_message(c, user_id, request.source_message_id, conversation_id)
            req = await owned(c, 'requirements', user_id, task['requirement_id'], lock=True)
            if req['current_revision_id'] != request.expected_requirement_revision_id:
                raise StateError('VERSION_CONFLICT', '需求已变化，请从当前需求继续')
            from app.infrastructure.persistence.multitask import validate_task_budget_on
            await validate_task_budget_on(c, user_id, req['current_revision_id'])
            ops, runs = table('operations'), table('runs')
            oldop = await one(c, sa.select(ops).where(ops.c.user_id == user_id, ops.c.task_id == request.task_id,
                ops.c.operation_type == 'continue', ops.c.source_message_id == request.source_message_id))
            if oldop:
                if str(oldop['input_payload'].get('from_run_id')) != str(request.from_run_id) and request.from_run_id:
                    raise StateError('IDEMPOTENCY_CONFLICT', '该继续消息已用于另一执行')
                return {'state': 'accepted', 'run': await one(c, sa.select(runs).where(runs.c.operation_id == oldop['id']))}
            query = sa.select(runs).where(runs.c.user_id == user_id, runs.c.conversation_id == conversation_id,
                runs.c.task_id == request.task_id)
            if request.from_run_id:
                query = query.where(runs.c.id == request.from_run_id)
            source = await one(c, query.order_by(runs.c.created_at.desc()).limit(1).with_for_update())
            if not source:
                raise StateError('NOT_FOUND', '没有可继续的执行', 404)
            if request.from_run_id is None and source['state'] in {'failed', 'cancelled'}:
                possible = (await c.execute(sa.select(runs.c.id, runs.c.state, runs.c.created_at).where(
                    runs.c.user_id == user_id, runs.c.conversation_id == conversation_id,
                    runs.c.task_id == request.task_id, runs.c.state.in_(['failed', 'cancelled']))
                    .order_by(runs.c.created_at.desc()).limit(3))).mappings().all()
                if len(possible) > 1:
                    return {'state': 'clarification_required', 'reason': '这个任务有多次未完成执行，请选择要继续的一次',
                        'candidates': [dict(p) for p in possible]}
            if source['state'] in {'queued', 'running'}:
                return {'state': 'already_running', 'run': source}
            if source['state'] == 'waiting_user':
                questions = table('clarifications')
                return {'state': 'waiting_user', 'questions': [dict(r) for r in (await c.execute(sa.select(questions).where(
                    questions.c.run_id == source['id'], questions.c.state == 'open'))).mappings()]}
            if source['state'] == 'succeeded':
                return {'state': 'already_completed', 'run': source}
            if self.scheduler is not None and admission_pool is None:
                raise StateError('SOURCE_STATE_CHANGED','来源状态刚刚改变，请重新确认后继续')
            saved = await one(c, sa.select(table('build_versions')).where(table('build_versions').c.user_id == user_id,
                table('build_versions').c.run_id == source['id']))
            if saved:
                return {'state': 'already_completed', 'run': source, 'version_id': str(saved['id'])}
            tools = table('tool_executions')
            readonly = {'requirement_read', 'catalog_search', 'product_read', 'price_read', 'benchmark_read',
                'knowledge_search', 'evidence_read', 'build_read', 'build_compare', 'check_explain', 'preferences_read'}
            uncertain = (await c.execute(sa.select(tools.c.id).where(tools.c.run_id == source['id'],
                tools.c.state == 'started', tools.c.tool_name.not_in(readonly)))).scalars().all()
            if uncertain:
                raise StateError('SIDE_EFFECT_RECONCILIATION_REQUIRED', '上一执行仍有操作结果需要核对，暂不重复执行')
            # Reuse exact immutable outputs only when all business input is unchanged. Never restore a model stack.
            same_input = source['requirement_revision_id'] == req['current_revision_id']
            rows = (await c.execute(sa.select(tools).where(tools.c.run_id == source['id'], tools.c.state == 'succeeded'))).mappings()
            references = [{'tool_execution_id': str(r['id']), 'tool_name': r['tool_name'], 'input_hash': r['input_hash'],
                'argument_sha256': (r['input_projection'] or {}).get('argument_sha256'),
                'contract_version': r['contract_version'], 'output_ref': r['output_ref'],
                'output_sha256': canonical_hash(r['output_projection'])} for r in rows
                if same_input and r['tool_name'] in readonly and r['output_projection']]
            profile = (await c.execute(sa.select(table('users').c.preference_profile_revision).where(table('users').c.id == user_id))).scalar_one()
            revision = await owned(c, 'requirement_revisions', user_id, req['current_revision_id'])
            manifest = {'schema_version': 'continuation-manifest-v1', 'source_run_id': str(source['id']),
                'requirement_revision_id': str(req['current_revision_id']), 'preference_profile_revision': profile,
                'requirement_input_sha256': revision['input_hash'], 'readonly_references': references,
                'revalidate_before_use': True, 'recompute_mutations': True}
            checkpoint_data=(source.get('checkpoint') or {}).get('data') or {}
            prior_profile=(checkpoint_data.get('preference_snapshot') or {}).get('profile_revision')
            archives=[]
            if same_input and prior_profile==profile:
                for key,ref in (checkpoint_data.get('archive_refs') or {}).items():
                    try:
                        key=str(UUID(key))
                        expected=Path(str(user_id))/str(source['id'])/(key+'.json')
                        if (Path(ref['path'])!=expected or ref['revision_id']!=str(req['current_revision_id'])
                                or len(ref['sha256'])!=64 or any(x not in '0123456789abcdef' for x in ref['sha256'])):
                            continue
                        archives.append(dict(archive_id=key,source_run_id=str(source['id']),
                            path=str(expected),sha256=ref['sha256'],revision_id=ref['revision_id']))
                    except (ValueError,KeyError,TypeError):
                        continue
            manifest['archive_references']=archives
            original = await owned(c, 'operations', user_id, source['operation_id'])
            if original.get('actor_type', 'human') != 'human' or original.get('effect_policy', 'apply_current') != 'apply_current':
                raise StateError('CONTROLLED_SOURCE_REQUIRED', '这个后台任务请从对应计划的运行入口继续，不能改变原有执行范围')
            from app.domain.agent_contracts import AgentTurnRequest
            original_request = (original['input_payload'] or {}).get('agent_request') or {}
            agent_request = dict(original_request, source_message_id=str(request.source_message_id),
                requirement_id=str(req['id']), expected_requirement_revision_id=str(req['current_revision_id']))
            if original_request.get('build_id'):
                build = await owned(c, 'builds', user_id, UUID(original_request['build_id']), lock=True)
                if build['requirement_id'] != req['id'] or str(build['current_version_id']) != str(original_request.get('expected_build_version_id')):
                    raise StateError('VERSION_CONFLICT', '当前配置已变化，请确认从哪个版本继续')
            agent_request = AgentTurnRequest.model_validate(agent_request).model_dump(mode='json')
            rid = uuid4()
            payload = dict(request.model_dump(mode='json'), from_run_id=str(source['id']),
                root_run_id=str(rid), agent_request=agent_request, resume_manifest=manifest)
            opid = await self._operation(c, user_id, 'continue', payload, conversation_id=conversation_id,
                task_id=request.task_id, source_message_id=request.source_message_id,
                requirement_revision_id=req['current_revision_id'],
                base_build_version_id=UUID(agent_request['expected_build_version_id']) if agent_request.get('expected_build_version_id') else None,
                budget_group_revision_id=req.get('budget_group_revision_id'))
            now = (await c.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
            values = dict(id=rid, user_id=user_id, conversation_id=conversation_id, task_id=request.task_id,
                requirement_revision_id=req['current_revision_id'], operation_id=opid, parent_run_id=None,
                root_run_id=rid, resume_from_run_id=source['id'], resume_checkpoint_ref=manifest,
                budget_group_revision_id=req.get('budget_group_revision_id'),
                continuation_reason='explicit_user_continue', state='queued', phase='understanding',
                checkpoint=new_run_checkpoint({'resume_manifest': manifest},linked_checkpoint=source.get('checkpoint')), checkpoint_schema_version='checkpoint-v1',
                deadline_at=now + timedelta(seconds=deadline_seconds))
            if 'domain_key' in runs.c:
                values['domain_key'] = task['domain_key']
            run = await one(c, runs.insert().values(**values).returning(runs))
            if self.scheduler is not None:
                run=await self.scheduler.admit_on(c,rid,pool=admission_pool,workload_class='heavy')
            from app.infrastructure.persistence.run_state import append_event
            await append_event(c, run, 'run.accepted', {'run_id': str(rid), 'continued_from': str(source['id'])})
            await event(c, 'run.ready', rid, {'run_id': str(rid), 'source_run_id': str(source['id'])})
            response = {'state': 'accepted', 'run': dict(run,checkpoint=public_checkpoint(run.get('checkpoint'))), 'manifest': manifest}
            await c.execute(idem.insert().values(id=uuid4(), user_id=user_id, operation_type='continue',
                idempotency_key=idempotency_key, input_hash=request_hash, operation_id=opid,
                response_status=202, response_body=json.loads(json.dumps(response, default=str)),
                expires_at=sa.func.clock_timestamp() + sa.text("interval '7 days'")))
            return response

    async def preference_index_payload(self, user_id, preference_id, revision_id):
        """Private-index consumer port: stale upserts and deleted content never reappear."""
        async with self.engine.connect() as c:
            p = await owned(c, 'user_preferences', user_id, preference_id)
            if p['state'] != 'active' or p['current_revision_id'] != revision_id:
                return None
            r = await owned(c, 'user_preference_revisions', user_id, revision_id)
            if r.get('redacted_at'):
                return None
            return dict(user_id=str(user_id), **public_fact(r))

    async def read_resume_artifact(self, user_id, run_id, tool_execution_id, *, argument_sha256,
            contract_version, validate_output):
        """Read a server-registered old artifact only after independent current publication/permission checks."""
        async with self.engine.begin() as c:
            run = await owned(c, 'runs', user_id, run_id)
            manifest = run.get('resume_checkpoint_ref') or {}
            matches = [r for r in manifest.get('readonly_references', []) if r['tool_execution_id'] == str(tool_execution_id)]
            if len(matches) != 1 or run.get('resume_from_run_id') is None:
                raise StateError('NOT_FOUND', '未登记这个可复用产物', 404)
            reference = matches[0]
            source = await owned(c, 'runs', user_id, run['resume_from_run_id'])
            if source['conversation_id'] != run['conversation_id'] or source['task_id'] != run['task_id']:
                raise StateError('NOT_FOUND', '恢复来源范围不一致', 404)
            revision = await owned(c, 'requirement_revisions', user_id, run['requirement_revision_id'])
            req = await owned(c, 'requirements', user_id, revision['requirement_id'])
            if req['current_revision_id'] != run['requirement_revision_id'] or revision['input_hash'] != manifest.get('requirement_input_sha256'):
                raise StateError('ARTIFACT_STALE', '当前需求已变化，请重做对应步骤')
            await self.assert_profile_version(user_id, manifest.get('preference_profile_revision'), connection=c)
            execution = await one(c, sa.select(table('tool_executions')).where(
                table('tool_executions').c.id == tool_execution_id, table('tool_executions').c.run_id == source['id']))
            if not execution or execution['state'] != 'succeeded' or not execution['output_projection']:
                raise StateError('ARTIFACT_STALE', '来源产物不完整')
            if (str(reference['contract_version']) != str(contract_version) or
                    reference.get('argument_sha256') != argument_sha256 or
                    execution['input_hash'] != reference['input_hash'] or
                    canonical_hash(execution['output_projection']) != reference['output_sha256']):
                raise StateError('ARTIFACT_STALE', '工具输入或合同已变化，请重做对应步骤')
            if validate_output is None or not await validate_output(c, run, reference, execution['output_projection']):
                raise StateError('ARTIFACT_STALE', '当前资料发布、时效或访问权限未通过复核')
            return execution['output_projection']


async def mirror_legacy_preference_on(c, user_id, row, old):
    """Compatibility write joins the new version/profile/event path in the same transaction."""
    if 'user_preference_revisions' not in schema.metadata.tables:
        return
    users = table('users')
    await c.execute(sa.select(users.c.id).where(users.c.id == user_id).with_for_update())
    value = row['value'].get('value')
    key = row['preference_key']
    conditions = None
    if key in {'color', 'noise_preference', 'upgrade_preference'} and value is not None:
        conditions = [{'attribute': key, 'operator': 'eq', 'value': value, 'unit': None}]
    if key in {'preferred_brands', 'excluded_brands'} and value:
        manufacturer, alias = table('manufacturers'), table('manufacturer_aliases')
        resolved = []
        for name in value:
            matches = (await c.execute(sa.select(manufacturer.c.id).where(manufacturer.c.name_key == name.strip().lower()).union(
                sa.select(alias.c.manufacturer_id).where(alias.c.alias_key == name.strip().lower())))).scalars().all()
            if len(matches) != 1:
                resolved = []
                break
            resolved.append(str(matches[0]))
        if resolved:
            conditions = [{'attribute': 'manufacturer_id', 'operator': 'in', 'value': resolved, 'unit': None}]
    labels = {'color': '外观颜色', 'noise_preference': '噪声倾向', 'preferred_brands': '优先品牌',
        'excluded_brands': '避免品牌', 'upgrade_preference': '升级倾向'}
    msg = await user_message(c, user_id, row['source_message_id'])
    rid = uuid4()
    await c.execute(table('user_preference_revisions').insert().values(id=rid, preference_id=row['id'],
        user_id=user_id, revision_number=row['version_number'], source_text=message_text(msg),
        statement=labels[key] + '：' + str(value), source_kind='message', source_message_id=row['source_message_id'],
        source_language='und', scope_kind='global', domain_key=None, applicability={'recipient': 'self', 'usages': []},
        polarity='avoid' if key == 'excluded_brands' else 'like', strength='required' if key == 'excluded_brands' else 'soft',
        normalized_conditions=conditions, normalization_version='preference-conditions-v1', parser_identity={'kind': 'legacy_five_key'}))
    await c.execute(table('user_preferences').update().where(table('user_preferences').c.id == row['id']).values(current_revision_id=rid))
    await c.execute(users.update().where(users.c.id == user_id).values(preference_profile_revision=users.c.preference_profile_revision + 1))
    await c.execute(table('user_preference_events').insert().values(id=uuid4(), user_id=user_id,
        preference_id=row['id'], event_type='update' if old else 'create',
        previous_revision_id=old.get('current_revision_id') if old else None, new_revision_id=rid,
        source_message_id=row['source_message_id'], source_hash=canonical_hash(message_text(msg))))
    await event(c, 'preference.index.upsert' if row['state'] == 'active' else 'preference.index.delete', row['id'],
        {'user_id': str(user_id), 'preference_id': str(row['id']), 'revision_id': str(rid)})
    row['current_revision_id'] = rid
