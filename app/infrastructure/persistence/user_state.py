"""Owned M2 transactions; immutable revisions and snapshots use database locks."""
from contextlib import asynccontextmanager
import json
from uuid import UUID, uuid4
import sqlalchemy as sa

from app.infrastructure.db import schema as s
from app.domain.state_contracts import (StateError, TrustedPrincipal, RequirementDraft, RequirementCreate,
    RequirementRevise, BuildCreate, VersionPointer, MessageInput, PreferenceInput, BuildDraft, canonical_hash)


def tables(): return s.state_tables


async def one(c, statement):
    row=(await c.execute(statement)).mappings().first()
    return dict(row) if row else None


async def owned(c,name,uid,key,*,lock=False):
    t=tables()[name]
    q=sa.select(t).where(t.c.id==key,t.c.user_id==uid)
    if lock:q=q.with_for_update()
    row=await one(c,q)
    if row is None:raise StateError('NOT_FOUND','资源不存在',404)
    await ensure_not_deleted(c,t.name,row)
    return row


async def ensure_not_deleted(c,name,row):
    if name in {'model_invocations','model_call_reservations','dependency_call_permits','user_preference_revisions','skill_revisions'}:return
    cid=(await c.execute(sa.select(sa.func.oria_private_conversation(name,sa.bindparam('private_row',type_=sa.dialects.postgresql.JSONB))),{'private_row':json.loads(json.dumps(dict(row),default=str))})).scalar_one()
    if cid:
        deleted=(await c.execute(sa.select(tables()['conversations'].c.id).where(tables()['conversations'].c.id==cid,tables()['conversations'].c.state=='deleted'))).first()
        if deleted:raise StateError('NOT_FOUND','资源不存在',404)


async def source_message(c,uid,message_id,conversation_id=None):
    if message_id is None:return
    row=await owned(c,'messages',uid,message_id)
    if row['role']!='user' or row.get('redacted_at') is not None or conversation_id and row['conversation_id']!=conversation_id:
        raise StateError('INVALID_ARGUMENT','来源必须是本会话用户消息',422)


async def outbox(c,topic,key,payload):
    await c.execute(tables()['outbox_events'].insert().values(id=uuid4(),topic=topic,aggregate_id=key,
        payload_schema_version='outbox-v1',payload=payload,state='pending',available_at=sa.func.clock_timestamp(),attempts=0,fencing_token=0))


async def idempotent_requirement(c,uid,namespace,key,payload,action):
    if key is None:return await action()
    if not isinstance(key,str) or not 1<=len(key)<=128:raise StateError('INVALID_ARGUMENT','无效幂等键',422)
    digest=canonical_hash(payload)
    await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':canonical_hash([str(uid),namespace,key])})
    t=tables();idem=t['idempotency_records'];ops=t['operations']
    old=await one(c,sa.select(idem).where(idem.c.user_id==uid,idem.c.operation_type==namespace,idem.c.idempotency_key==key).with_for_update())
    if old:
        if old['input_hash']!=digest:raise StateError('IDEMPOTENCY_CONFLICT','幂等键对应不同输入')
        if old['response_body'] is None:raise StateError('STATE_INCONSISTENCY','幂等结果缺失',503)
        return old['response_body']
    opid=uuid4()
    input_payload=payload.model_dump(mode='json') if hasattr(payload,'model_dump') else payload
    await c.execute(ops.insert().values(id=opid,user_id=uid,operation_type=namespace,input_hash=digest,
        input_payload=input_payload,input_schema_version='requirement-operation-v1',state='accepted',updated_at=sa.func.clock_timestamp()))
    iid=uuid4();await c.execute(idem.insert().values(id=iid,user_id=uid,operation_type=namespace,idempotency_key=key,input_hash=digest,operation_id=opid,expires_at=sa.func.clock_timestamp()+sa.text("interval '7 days'")))
    result=await action()
    result=json.loads(json.dumps(result,default=str))
    revision=result['revision'] if 'revision' in result else result
    await c.execute(ops.update().where(ops.c.id==opid).values(state='completed',requirement_revision_id=UUID(revision['id']),result_ref=UUID(revision['id']),updated_at=sa.func.clock_timestamp()))
    await c.execute(idem.update().where(idem.c.id==iid,idem.c.user_id==uid,idem.c.operation_id==opid,idem.c.input_hash==digest).values(response_status=201,response_body=result))
    return result


async def validate_requirement(c,uid,draft,conversation_id):
    for p in draft.field_provenance.values():await source_message(c,uid,p.message_id,conversation_id)
    if draft.preference_exceptions:
        from app.infrastructure.persistence.identity import validate_task_exceptions_on
        await validate_task_exceptions_on(c,uid,conversation_id,draft.preference_exceptions)
    ids={x.product_id for x in draft.owned_items}|set(draft.locked_items)
    if ids:
        found=(await c.execute(sa.select(s.products.c.id).where(s.products.c.id.in_(ids),s.products.c.status=='catalogued'))).scalars().all()
        if set(found)!=ids:raise StateError('INVALID_ARGUMENT','需求含不可用商品引用',422)


async def append_revision_locked(c,user_id,requirement_id,expected_revision_id,draft,source_message_id=None):
    draft=RequirementDraft.model_validate(draft)
    from app.infrastructure.persistence.multitask import _revise_shared_requirement_on
    shared=await _revise_shared_requirement_on(c,user_id,requirement_id,expected_revision_id,draft,source_message_id)
    if shared is not None:return shared
    req=await owned(c,'requirements',user_id,requirement_id,lock=True)
    if req['current_revision_id']!=expected_revision_id:raise StateError('VERSION_CONFLICT','需求版本已变化')
    if req['state']!='active':raise StateError('STATE_CONFLICT','需求已归档')
    await source_message(c,user_id,source_message_id,req['conversation_id'])
    await validate_requirement(c,user_id,draft,req['conversation_id'])
    revisions=tables()['requirement_revisions']
    number=(await c.execute(sa.select(sa.func.coalesce(sa.func.max(revisions.c.revision_number),0)).where(revisions.c.requirement_id==requirement_id))).scalar_one()+1
    payload=draft.model_dump(mode='json')
    provenance=dict(payload['field_provenance'])
    for key in payload.keys()-{'field_provenance'}:
        path='/'+key
        if path not in provenance:
            explicit=key in draft.model_fields_set
            provenance[path]={'source_kind':'explicit_user' if explicit else 'assumption',
                'message_id':str(source_message_id) if explicit and source_message_id else None,
                'reason':'authenticated_structured_input' if explicit else 'requirement_contract_default'}
    payload['field_provenance']=provenance
    revision=await one(c,revisions.insert().values(id=uuid4(),requirement_id=requirement_id,user_id=user_id,
        revision_number=number,supersedes_id=expected_revision_id,source_message_id=source_message_id,
        capability=draft.capability,pricing_mode=draft.pricing_mode,budget_minor=draft.budget_minor,currency=draft.currency,
        payload=payload,payload_schema_version='requirement-v1',field_provenance=provenance,input_hash=canonical_hash(payload),
        task_id=req.get('task_id'),domain_key=req.get('domain_key') or 'pc_tower',
        budget_group_revision_id=req.get('budget_group_revision_id')).returning(revisions))
    await c.execute(tables()['requirements'].update().where(tables()['requirements'].c.id==requirement_id).values(current_revision_id=revision['id'],updated_at=sa.func.clock_timestamp()))
    await outbox(c,'requirement.revised',requirement_id,{'requirement_id':str(requirement_id),'revision_id':str(revision['id'])})
    return revision


async def version_read(c,uid,version_id):
    v=await owned(c,'build_versions',uid,version_id)
    items=tables()['build_items']; components=tables()['build_item_components']; evals=tables()['build_evaluations']; links=tables()['evaluation_evidence']
    v['items']=[dict(r) for r in (await c.execute(sa.select(items).where(items.c.build_version_id==version_id).order_by(items.c.position))).mappings()]
    for item in v['items']:
        item['components']=[dict(r) for r in (await c.execute(sa.select(components).where(components.c.parent_item_id==item['id']).order_by(components.c.resource_key))).mappings()]
    v['evaluations']=[dict(r) for r in (await c.execute(sa.select(evals).where(evals.c.build_version_id==version_id))).mappings()]
    for e in v['evaluations']:
        e['evidence_ids']=list((await c.execute(sa.select(links.c.evidence_id).where(links.c.evaluation_id==e['id']))).scalars())
    return v


async def save_build_version(c,user_id,build_id,requirement_revision_id,operation_id,run_id,expected_version_id,draft):
    """Caller owns run lock/fence and transaction; this helper locks requirement then build."""
    operation=await owned(c,'operations',user_id,operation_id)
    if operation.get('effect_policy','apply_current') not in {'apply_current','save_only'}:
        raise StateError('FORBIDDEN','当前运行仅允许只读分析',403)
    draft=BuildDraft.model_validate(draft)
    root=await owned(c,'builds',user_id,build_id)
    historical=None
    if operation.get('actor_type')=='automation' and operation.get('effect_policy')=='save_only':
        from app.infrastructure.persistence.automation_context import validate_save_only_context_on
        source_run=await owned(c,'runs',user_id,run_id)
        historical=await validate_save_only_context_on(c,user_id,source_run,operation,
            expected_requirement_revision_id=requirement_revision_id,expected_build_version_id=expected_version_id)
    req=await owned(c,'requirements',user_id,root['requirement_id'],lock=True)
    build=await owned(c,'builds',user_id,build_id,lock=True)
    if historical is None and (req['current_revision_id']!=requirement_revision_id or build['current_version_id']!=expected_version_id):
        raise StateError('VERSION_CONFLICT','需求或当前方案已变化')
    rev=await owned(c,'requirement_revisions',user_id,requirement_revision_id)
    if rev['requirement_id']!=req['id'] or rev['pricing_mode']!=draft.pricing_mode:raise StateError('INVALID_ARGUMENT','需求或价格口径不一致',422)
    if rev['budget_minor'] is not None and draft.new_purchase_total_minor is not None and draft.new_purchase_total_minor>rev['budget_minor']:
        raise StateError('BUDGET_EXCEEDED','新购总额超过预算',422)
    owned_limits={UUID(x['product_id']):x['quantity'] for x in rev['payload']['owned_items'] if x['acquisition']=='owned'}
    locked_ids={UUID(x) for x in rev['payload']['locked_items']}|{UUID(x['product_id']) for x in rev['payload']['owned_items'] if x['locked']}
    installed_owned={}
    for item in draft.items:
        if item.acquisition=='owned':
            if item.product_id not in owned_limits:raise StateError('INVALID_ARGUMENT','已有条目未在当前需求声明持有',422)
            installed_owned[item.product_id]=installed_owned.get(item.product_id,0)+item.installed_quantity
    for product_id in locked_ids:
        retained=[item for item in draft.items if item.product_id==product_id]
        if not retained or not any(item.installed_quantity>0 for item in retained) or not all(item.locked for item in retained):
            raise StateError('LOCKED_ITEM_CONFLICT','锁定商品不得缺失、替换或解除锁定',422)
    ids={i.product_id for i in draft.items}
    products={r['id']:dict(r) for r in (await c.execute(sa.select(s.products).where(s.products.c.id.in_(ids)))).mappings()}
    frozen_specs={}
    for category in {i.category for i in draft.items}:
        spec_table=s.SPEC_TABLES[category]
        frozen_specs.update({r['product_id']:dict(r) for r in (await c.execute(sa.select(spec_table).where(spec_table.c.product_id.in_(ids)))).mappings()})
    for product_id, quantity in installed_owned.items():
        category = products[product_id]['category']
        factor = frozen_specs.get(product_id, {}).get('module_count' if category == 'RAM' else 'pack_count') if category in {'RAM', 'CaseFan'} else 1
        if type(factor) is not int or factor <= 0 or quantity > owned_limits[product_id] * factor:
            raise StateError('INVALID_ARGUMENT','已有商品装配数量超过当前需求持有数量',422)
    benchmark_ids={i.benchmark_value_id for i in draft.items if i.benchmark_value_id}
    frozen_metrics={r['id']:dict(r) for r in (await c.execute(sa.select(s.benchmark_values).where(s.benchmark_values.c.id.in_(benchmark_ids)))).mappings()} if benchmark_ids else {}
    for i in draft.items:
        p=products.get(i.product_id)
        if not p or p['status']!='catalogued' or p['category']!=i.category or p['spec_revision']!=i.spec_revision:
            raise StateError('INVALID_ARGUMENT','商品身份或规格修订不一致',422)
        source_id=i.reference_price_id or i.price_estimate_id or i.price_observation_id
        if i.acquisition=='new' and i.unit_price_minor is not None:
            if source_id is None:raise StateError('INVALID_ARGUMENT','新购价格缺少来源',422)
            if i.reference_price_id:
                pr=await one(c,sa.select(s.product_reference_prices).where(s.product_reference_prices.c.id==source_id,s.product_reference_prices.c.product_id==i.product_id))
                amount=pr.get('reference_price_minor') if pr else None
                kind='observed_reference'
            elif i.price_estimate_id:
                pr=await one(c,sa.select(s.product_price_estimates).where(s.product_price_estimates.c.id==source_id,s.product_price_estimates.c.product_id==i.product_id))
                amount=pr.get('amount_minor') if pr else None
                kind=pr.get('estimate_kind') if pr else None
            else:
                pr=await one(c,sa.select(s.price_observations,s.offers.c.product_id).join(s.offers,s.offers.c.id==s.price_observations.c.offer_id).where(s.price_observations.c.id==source_id,s.offers.c.product_id==i.product_id))
                amount=pr.get('current_price_minor') if pr else None
                kind='observed_current_offer'
            if not pr or amount!=i.unit_price_minor or pr['currency']!=draft.currency or i.price_kind!=kind:raise StateError('INVALID_ARGUMENT','价格来源归属、性质或金额不一致',422)
        if draft.pricing_mode=='current_purchase':
            from app.infrastructure.persistence.catalog_reads import CatalogReadSession, PublishedDictionary, ROOT
            from app.infrastructure.persistence.performance_reviews import PerformanceReviewRegistry
            from app.application.services.read_projections import project_price
            session=CatalogReadSession(c,PublishedDictionary(ROOT),{},PerformanceReviewRegistry(ROOT))
            price=project_price(await session.read_product(i.product_id),pricing_mode='current_purchase')
            if i.acquisition=='new' and (price.status!='eligible' or price.selected_record_id!=i.price_observation_id or price.amount_minor!=i.unit_price_minor):
                raise StateError('PRICE_CHANGED','当前可购资格或价格已变化，请重新求解',409)
        if i.benchmark_value_id is not None and i.benchmark_value_id!=p['default_benchmark_value_id']:
            raise StateError('INVALID_ARGUMENT','主分引用不属于当前采用商品',422)
    versions=tables()['build_versions'];number=(await c.execute(sa.select(sa.func.coalesce(sa.func.max(versions.c.version_number),0)).where(versions.c.build_id==build_id))).scalar_one()+1
    data=draft.model_dump(mode='json');vid=uuid4()
    await c.execute(versions.insert().values(id=vid,build_id=build_id,user_id=user_id,version_number=number,
        parent_build_version_id=expected_version_id,requirement_revision_id=requirement_revision_id,operation_id=operation_id,run_id=run_id,
        **{k:getattr(draft,k) for k in ('result_kind','pricing_mode','currency','new_purchase_total_minor','reference_total_minor','current_purchase_total_minor','data_versions','result_summary')},
        result_schema_version='build-result-v1',input_hash=canonical_hash(data)))
    for i in draft.items:
        iid=uuid4();values=i.model_dump(exclude={'components'});values['id']=iid;values['build_version_id']=vid;values['snapshot_schema_version']='build-item-v1'
        # The authoritative product projection is frozen by the service, not trusted from a model.
        values['fact_snapshot']=json.loads(json.dumps({'product_id':str(i.product_id),'product_name':products[i.product_id]['name'],
            'category':i.category,'spec_revision':i.spec_revision,'specs':frozen_specs.get(i.product_id),
            'power_mode':rev['payload']['power_mode'],'benchmark':frozen_metrics.get(i.benchmark_value_id),
            'input_annotations':i.fact_snapshot},default=str))
        await c.execute(tables()['build_items'].insert().values(**values))
        for comp in i.components:
            if comp.source_evidence_id is None:
                source=comp.resource_snapshot
                try:
                    source_id=UUID(str(source.get('source_record_id')))
                except (ValueError,TypeError):
                    raise StateError('INVALID_ARGUMENT','装配附带资源缺少证据',422)
                record=await one(c,sa.select(s.source_records).where(s.source_records.c.id==source_id,s.source_records.c.product_id==i.product_id,s.source_records.c.validation_status=='valid'))
                if not record or source.get('record_sha256')!=record['record_sha256']:
                    raise StateError('INVALID_ARGUMENT','装配附带资源来源不一致',422)
            await c.execute(tables()['build_item_components'].insert().values(id=uuid4(),parent_item_id=iid,**comp.model_dump(),snapshot_schema_version='build-component-v1'))
    for e in draft.evaluations:
        eid=uuid4();await c.execute(tables()['build_evaluations'].insert().values(id=eid,build_version_id=vid,**e.model_dump(exclude={'evidence_ids'}),schema_version='evaluation-v1'))
        for evidence_id in e.evidence_ids:await c.execute(tables()['evaluation_evidence'].insert().values(id=uuid4(),evaluation_id=eid,evidence_id=evidence_id))
    if operation.get('effect_policy','apply_current') != 'save_only':
        await c.execute(tables()['builds'].update().where(tables()['builds'].c.id==build_id).values(current_version_id=vid,updated_at=sa.func.clock_timestamp()))
    return await version_read(c,user_id,vid)


class PostgresUserState:
    def __init__(self,engine):self.engine=engine

    @asynccontextmanager
    async def transaction(self):
        async with self.engine.begin() as c:yield c

    async def bind_identity(self,principal):
        if not isinstance(principal,TrustedPrincipal) or not principal.issuer or not principal.subject:raise StateError('UNAUTHENTICATED','缺少可信身份',401)
        async with self.transaction() as c:
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':canonical_hash([principal.issuer,principal.subject])})
            t=tables();identity=await one(c,sa.select(t['auth_identities']).where(t['auth_identities'].c.issuer==principal.issuer,t['auth_identities'].c.subject==principal.subject))
            if identity:
                user=await one(c,sa.select(t['users']).where(t['users'].c.id==identity['user_id']))
                if identity['disabled_at'] or user['status']!='active':raise StateError('FORBIDDEN','身份已停用',403)
                await c.execute(t['auth_identities'].update().where(t['auth_identities'].c.id==identity['id']).values(last_authenticated_at=sa.func.clock_timestamp()))
                return user
            uid=uuid4();user=await one(c,t['users'].insert().values(id=uid,status='active',display_name=principal.display_name,updated_at=sa.func.clock_timestamp()).returning(t['users']))
            await c.execute(t['auth_identities'].insert().values(id=uuid4(),user_id=uid,issuer=principal.issuer,subject=principal.subject,last_authenticated_at=sa.func.clock_timestamp()))
            return user

    async def create_conversation(self,uid,title=None):
        async with self.transaction() as c:
            t=tables()['conversations'];return await one(c,t.insert().values(id=uuid4(),user_id=uid,title=title,state='active',updated_at=sa.func.clock_timestamp()).returning(t))

    async def list_conversations(self,uid,*,state="active"):
        async with self.transaction() as c:
            t=tables()['conversations'];m=tables()['messages']
            last=sa.select(m.c.conversation_id,sa.func.max(m.c.created_at).label('last_message_at')).where(
                m.c.user_id==uid,m.c.role=='user',m.c.redacted_at.is_(None)).group_by(m.c.conversation_id).subquery()
            return [dict(r) for r in (await c.execute(sa.select(t,last.c.last_message_at).outerjoin(last,last.c.conversation_id==t.c.id)
                .where(t.c.user_id==uid,t.c.state==state).order_by(last.c.last_message_at.desc().nullslast(),t.c.id).limit(100))).mappings()]

    async def get_conversation(self,uid,cid):
        async with self.transaction() as c:return await owned(c,'conversations',uid,cid)

    async def add_message(self,uid,cid,data):
        data=MessageInput.model_validate(data)
        async with self.transaction() as c:
            conv=await owned(c,'conversations',uid,cid,lock=True)
            if conv['state']!='active':raise StateError('STATE_CONFLICT','会话不可写')
            t=tables()['messages'];body={'text':data.text,'attachments':[]}
            if data.client_message_id:
                prior=await one(c,sa.select(t).where(t.c.conversation_id==cid,t.c.client_message_id==data.client_message_id))
                if prior:
                    if (prior['role']!='user' or prior.get('redacted_at') is not None or prior['body'].get('text')!=data.text or prior['body'].get('attachments',[])!=[]):raise StateError('IDEMPOTENCY_CONFLICT','消息重试键输入不同')
                    return prior
            seq=(await c.execute(sa.select(sa.func.coalesce(sa.func.max(t.c.sequence),0)).where(t.c.conversation_id==cid))).scalar_one()+1
            return await one(c,t.insert().values(id=uuid4(),conversation_id=cid,user_id=uid,sequence=seq,role='user',body=body,body_schema_version='message-v1',client_message_id=data.client_message_id).returning(t))

    async def list_messages(self,uid,cid):
        async with self.transaction() as c:
            await owned(c,'conversations',uid,cid);t=tables()['messages']
            return [dict(r) for r in (await c.execute(sa.select(t).where(t.c.conversation_id==cid,t.c.user_id==uid).order_by(t.c.sequence).limit(500))).mappings()]

    async def put_preference(self,uid,key,data):
        data=PreferenceInput.model_validate(data)
        if key not in {'color','noise_preference','preferred_brands','excluded_brands','upgrade_preference'}:raise StateError('INVALID_ARGUMENT','未知长期偏好',422)
        if key in {'preferred_brands','excluded_brands'} and (not isinstance(data.value,list) or not all(isinstance(v,str) for v in data.value)):raise StateError('INVALID_ARGUMENT','品牌偏好必须是字符串列表',422)
        if key not in {'preferred_brands','excluded_brands'} and data.state=='active' and not isinstance(data.value,str):raise StateError('INVALID_ARGUMENT','偏好必须是文本',422)
        if key=='noise_preference' and data.state=='active' and data.value not in ('quiet','balanced','performance'):raise StateError('INVALID_ARGUMENT','未知噪声偏好',422)
        async with self.transaction() as c:
            await source_message(c,uid,data.source_message_id)
            if 'preference_profile_revision' in tables()['users'].c:
                await c.execute(sa.select(tables()['users'].c.id).where(tables()['users'].c.id==uid).with_for_update())
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':canonical_hash([str(uid),key])})
            t=tables()['user_preferences'];old=await one(c,sa.select(t).where(t.c.user_id==uid,t.c.preference_key==key).with_for_update())
            if (old['version_number'] if old else 0)!=data.expected_version:raise StateError('VERSION_CONFLICT','偏好版本已变化')
            values={'value':{'value':data.value},'version_number':data.expected_version+1,'source_message_id':data.source_message_id,'state':data.state,'updated_at':sa.func.clock_timestamp(),'schema_version':'preference-v1'}
            q=t.update().where(t.c.id==old['id']).values(**values) if old else t.insert().values(id=uuid4(),user_id=uid,preference_key=key,**values)
            row=await one(c,q.returning(t))
            from app.infrastructure.persistence.identity import mirror_legacy_preference_on
            await mirror_legacy_preference_on(c,uid,row,old)
            return row

    async def list_preferences(self,uid):
        async with self.transaction() as c:
            t=tables()['user_preferences'];return [dict(r) for r in (await c.execute(sa.select(t).where(t.c.user_id==uid).order_by(t.c.preference_key))).mappings()]

    async def create_requirement(self,uid,data,*,idempotency_key=None):
        data=RequirementCreate.model_validate(data)
        async with self.transaction() as c:
            async def create():
                await owned(c,'conversations',uid,data.conversation_id)
                rid=uuid4();await c.execute(tables()['requirements'].insert().values(id=rid,user_id=uid,conversation_id=data.conversation_id,state='active',updated_at=sa.func.clock_timestamp()))
                revision=await append_revision_locked(c,uid,rid,None,data.draft,data.source_message_id)
                return {'requirement':await owned(c,'requirements',uid,rid),'revision':revision}
            return await idempotent_requirement(c,uid,'requirement.create',idempotency_key,data,create)

    async def revise_requirement(self,uid,rid,data,*,idempotency_key=None):
        data=RequirementRevise.model_validate(data)
        async with self.transaction() as c:
            async def revise():return await append_revision_locked(c,uid,rid,data.expected_requirement_revision_id,data.draft,data.source_message_id)
            return await idempotent_requirement(c,uid,'requirement.revise',idempotency_key,{'requirement_id':str(rid),'input':data.model_dump(mode='json')},revise)

    async def get_requirement(self,uid,rid):
        async with self.transaction() as c:
            req=await owned(c,'requirements',uid,rid);return {'requirement':req,'revision':await owned(c,'requirement_revisions',uid,req['current_revision_id'])}

    async def create_build(self,uid,data):
        data=BuildCreate.model_validate(data)
        async with self.transaction() as c:
            req=await owned(c,'requirements',uid,data.requirement_id)
            if req['conversation_id']!=data.conversation_id:raise StateError('INVALID_ARGUMENT','方案会话不匹配',422)
            t=tables()['builds'];return await one(c,t.insert().values(id=uuid4(),user_id=uid,conversation_id=data.conversation_id,requirement_id=data.requirement_id,title=data.title,state='active',updated_at=sa.func.clock_timestamp()).returning(t))

    async def get_build(self,uid,bid):
        async with self.transaction() as c:
            build=await owned(c,'builds',uid,bid);t=tables()['build_versions']
            return {'build':build,'versions':[dict(r) for r in (await c.execute(sa.select(t).where(t.c.build_id==bid,t.c.user_id==uid).order_by(t.c.version_number))).mappings()]}

    async def get_version(self,uid,version_id):
        async with self.transaction() as c:return await version_read(c,uid,version_id)

    async def set_current_version(self,uid,bid,data):
        data=VersionPointer.model_validate(data)
        async with self.transaction() as c:
            build=await owned(c,'builds',uid,bid,lock=True);version=await owned(c,'build_versions',uid,data.version_id)
            if version['build_id']!=bid:raise StateError('NOT_FOUND','资源不存在',404)
            if build['current_version_id']!=data.expected_version_id:raise StateError('VERSION_CONFLICT','当前方案版本已变化')
            await c.execute(tables()['builds'].update().where(tables()['builds'].c.id==bid).values(current_version_id=data.version_id,updated_at=sa.func.clock_timestamp()))
            return build|{'current_version_id':data.version_id}

    async def compare_versions(self,uid,bid,left,right):
        async with self.transaction() as c:
            if bid is not None:await owned(c,'builds',uid,bid)
            a,b=await version_read(c,uid,left),await version_read(c,uid,right)
            if bid is not None:
                if a['build_id']!=bid or b['build_id']!=bid:raise StateError('NOT_FOUND','资源不存在',404)
            else:
                ar,br=await owned(c,'builds',uid,a['build_id']),await owned(c,'builds',uid,b['build_id'])
                if not ar.get('task_id') or any(ar.get(key)!=br.get(key) for key in ('task_id','conversation_id','requirement_id')):
                    raise StateError('NOT_FOUND','资源不存在',404)
            ai={i['slot_key']+':'+str(i['position']):i for i in a['items']};bi={i['slot_key']+':'+str(i['position']):i for i in b['items']}
            def comparable(i):
                values={k:v for k,v in i.items() if k not in {'id','build_version_id','created_at','components'}}
                values['components']=[{k:v for k,v in comp.items() if k not in {'id','parent_item_id','created_at'}} for comp in i['components']]
                return values
            return {'left':left,'right':right,'added':[bi[k] for k in bi.keys()-ai.keys()],'removed':[ai[k] for k in ai.keys()-bi.keys()],
                'changed':[{'before':ai[k],'after':bi[k]} for k in sorted(ai.keys()&bi.keys()) if comparable(ai[k])!=comparable(bi[k])],
                'unchanged':[bi[k] for k in sorted(ai.keys()&bi.keys()) if comparable(ai[k])==comparable(bi[k])],
                'new_purchase_delta_minor':None if a['new_purchase_total_minor'] is None or b['new_purchase_total_minor'] is None else b['new_purchase_total_minor']-a['new_purchase_total_minor']}
