"""M6 writes prepare validated projections before entering fenced business commits."""
import json
import re
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError, field_validator

from app.domain.agent_contracts import PreparedAction, ToolDefinition, ToolResult, ToolError, AgentStop, validation_error_locations
from app.domain.optimizer_contracts import OptimizeRequest
from app.domain.state_contracts import Input, RequirementDraft, StateError


BUILD_REVIEW_MAX_OUTPUT_BYTES=32768


class Empty(Input):
    pass


class RequirementChange(Input):
    field: Literal['budget_minor','games','applications','resolution','color','noise_preference',
                   'appearance','upgrade_preference','usage_weights','must_have_features',
                   'minimum_capacities','required_storage_type','required_brands','excluded_brands','locked_items',
                   'owned_items','allowed_change_categories','allow_discrete_gpu',
                   'require_integrated_graphics','allow_overclock','power_mode']
    value: Any = Field(description='Value must match field exactly: budget_minor is a positive integer in CNY minor units; '
        'usage_weights is an object with only gaming, office, compute, rendering, editing, storage, general keys, '
        'finite nonnegative numeric values (no booleans), and at least one positive value if nonempty; '
        'minimum_capacities uses CPU/GPU/Motherboard/RAM/Storage/PSU/CPUCooler/PCCase/CaseFan keys with positive integer values; '
        'required_storage_type is SSD, HDD or SSHD when the user explicitly requires all storage to use that type; '
        'games/applications/must_have_features are string arrays; required_brands/excluded_brands/locked_items are UUID arrays; '
        'owned_items contains product_id UUID, quantity integer 1..32, optional locked boolean and acquisition owned/new; '
        'allowed_change_categories is a category array; noise_preference is quiet/balanced/performance or null; '
        'color/resolution/appearance/upgrade_preference are strings or null. Safety-sensitive power/GPU modes require structured confirmation. '
        'No string-to-number or boolean-to-number coercion.')
    source_span: str = Field(min_length=1,max_length=2000)

    @field_validator('value')
    @classmethod
    def field_value(cls,value,info):
        name=info.data.get('field')
        if name is None:return value
        field=RequirementDraft.model_fields[name]
        annotation=Annotated[field.annotation,*field.metadata] if field.metadata else field.annotation
        TypeAdapter(annotation).validate_json(json.dumps(value,allow_nan=False),strict=True)
        if name=='budget_minor' and (type(value) is not int or value<=0):raise ValueError('Expected positive minor units')
        if name=='usage_weights':RequirementDraft.weights(value)
        if name=='minimum_capacities':RequirementDraft.positive_specs(value)
        return value


class Revise(Input):
    changes: list[RequirementChange] = Field(min_length=1,max_length=24)


class Clarify(Input):
    field: Literal['budget_minor','usage_weights','resolution','owned_items','locked_items',
                   'allowed_change_categories','pricing_mode','budget_scope']
    question: str = Field(min_length=1,max_length=500)


class Preference(Input):
    key: Literal['color','noise_preference','preferred_brands','excluded_brands','upgrade_preference']
    value: str | list[str] | None
    source_span: str = Field(min_length=1,max_length=2000)
    expected_version: int = Field(strict=True,ge=0)
    state: Literal['active','revoked'] = 'active'


class Solve(Input):
    max_results: int = Field(default=3,strict=True,ge=1,le=3)
    selected_solution_sha256: str | None = Field(default=None,pattern=r"^[a-f0-9]{64}$",description="先不传此字段取得真实候选并审阅，再传已观察的候选指纹确认保存；不得编造指纹。")
    review_attempt: int = Field(default=0,strict=True,ge=0,le=2,description="需要重新比较时递增；最多三轮预览，共享原期限及费用。")


ACTION_SCHEMA = {'type':'object','properties':{'action':{'type':'string'},'reference':{'type':['string','null']},
    'summary':{'type':'object'}},'required':['action','reference','summary'],'additionalProperties':False}


def action(ctx,name,reference=None,summary=None,status='ok'):
    return ToolResult(status=status,data={'action':name,'reference':reference,'summary':summary or {}},
                      requirement_revision_id=ctx.requirement_revision_id)


def _explicit(text, span):
    if span not in text or not span.strip():
        raise StateError('SOURCE_SPAN_MISMATCH','变更必须来自本次用户原文',422)


def _negated(text,span,action_pattern):
    position=text.find(span)
    surrounding=text[max(0,position-16):position+len(span)]
    return bool(re.search(r'(?:不要|不必|不用|别|不想|do not|don.t|never|not)\s*(?:长期|一直|再|帮我)?\s*(?:'+action_pattern+r')',surrounding,re.I))


_STORAGE_TYPE_TERMS = {
    'SSD': r'(?<!混合)固态(?!混合)(?:硬盘|盘)?|(?<![A-Z0-9])SSDs?(?![A-Z0-9])|solid[- ]state drives?',
    'HDD': r'机械硬盘|机械盘|机械|(?<![A-Z0-9])HDDs?(?![A-Z0-9])|mechanical hard drives?',
    'SSHD': r'(?:固态)?混合(?:硬盘|盘)|(?<![A-Z0-9])SSHDs?(?![A-Z0-9])|hybrid drives?',
}
_CLAUSE_BOUNDARY = re.compile(r'[，,。；;！？!?\n]')
_STORAGE_SCOPE_CONFLICT = re.compile(
    r'不要|不用|别|不必|无需|不想|不需要|不是|并非|不强制|不一定|不只|不限于|'
    r'可以|也行|也可|都行|最好|优先|偏好|或|如果|例如|对比|是否|系统盘|启动盘|数据盘|至少一块|'
    r"\b(?:not|never|don['’]t|prefer|optional|either|or|if|boot drive|system drive)\b", re.I)


def _storage_type_is_explicit(text, span, value):
    if value is None:
        clause = r'(?:取消|解除)(?:存储|硬盘|磁盘)(?:介质|类型)限制|(?:存储|硬盘|磁盘)(?:介质|类型)不限'
    else:
        term = f'(?:{_STORAGE_TYPE_TERMS[value]})'
        verb = r'(?:使用|采用|选择|限定为|指定为|改成|换成|装|用|要|选|买|是|为)'
        mandate = (rf'(?:(?:只(?:能|准|许)?|仅(?:能)?|必须|务必|全部|全都|都|均|一律)\s*{verb}?|'
                   rf'(?:存储|硬盘|磁盘)(?:介质|类型)\s*{verb}|\b(?:only|must)\s+(?:(?:use|be)\s+)?)')
        capacity = r'(?:\d+(?:\.\d+)?\s*(?:[GT]B|[GT])\s*)?'
        clause = rf'{mandate}\s*{capacity}{term}|{term}\s+only\b'
    span_start = text.find(span)
    for proof in re.finditer(clause, span, re.I):
        start, end = span_start + proof.start(), span_start + proof.end()
        prefix = _CLAUSE_BOUNDARY.split(text[:start])[-1]
        suffix = _CLAUSE_BOUNDARY.split(text[end:])[0]
        context = prefix + proof.group() + suffix
        alternative = value is not None and any(
            storage_type != value and re.search(pattern, context, re.I)
            for storage_type, pattern in _STORAGE_TYPE_TERMS.items())
        if (not alternative and not _STORAGE_SCOPE_CONFLICT.search(context)
                and text[end + len(suffix):end + len(suffix) + 1] not in ('?', '？')):
            return True
    return False


def apply_changes(original, changes, text, observed_ids):
    """No source document, remembered preference or model arithmetic can raise a budget."""
    draft=RequirementDraft.model_validate(original)
    payload=draft.model_dump(mode='json');seen=set()
    for change in changes:
        field=change.field;span=change.source_span
        _explicit(text,span)
        if field in seen:raise StateError('INVALID_ARGUMENT','同一字段不能重复变更',422)
        seen.add(field)
        if field=='budget_minor':
            if type(change.value) is not int or change.value<=0:
                raise StateError('INVALID_ARGUMENT','预算须为整数分',422)
            numbers=[]
            for match in re.finditer(r'(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(万元|万|千元|千|k|w|元|块|rmb|cny|yuan)?',span,re.I):
                from decimal import Decimal
                unit=(match[2] or '').lower()
                multiplier=1_000_000 if unit in {'万','万元','w'} else 100_000 if unit in {'千','千元','k'} else 100
                amount=Decimal(match[1])*multiplier
                if amount==amount.to_integral_value():numbers.append(int(amount))
            if change.value not in numbers or re.search(r'不要|不是|并非|not\b',span,re.I) or _negated(text,span,r'预算|budget|\d'):
                raise StateError('BUDGET_SOURCE_MISMATCH','预算与原文数值或否定条件不符，请澄清',422)
        elif field == 'required_storage_type' and not _storage_type_is_explicit(text, span, change.value):
            raise StateError('STORAGE_TYPE_SOURCE_MISMATCH','存储类型变更缺少用户明确授权',422)
        elif field in {'locked_items','owned_items','required_brands','excluded_brands','allowed_change_categories'}:
            # Identity changes require source IDs explicitly submitted by the user;
            # an alias observation alone does not grant replacement permission.
            values=change.value if isinstance(change.value,list) else []
            ids=[v.get('product_id') if isinstance(v,dict) else v for v in values]
            if any(str(v) not in span for v in ids):
                raise StateError('IDENTITY_CONFIRMATION_REQUIRED','请用商品选择控件确认准确对象',422)
            if field in {'locked_items','owned_items'} and any(str(v) not in observed_ids for v in ids):
                raise StateError('IDENTITY_CONFIRMATION_REQUIRED','准确商品尚未核对',422)
            if field=='locked_items':
                removed=set(payload[field])-set(change.value)
                if removed and (not re.search(r'解锁|取消锁定|unlock',span,re.I)
                    or _negated(text,span,r'解锁|取消锁定|unlock')
                    or len(payload[field])>1 and not re.search(r'全部|所有|all',span,re.I) and any(str(v) not in span for v in removed)):
                    raise StateError('LOCK_REMOVAL_NOT_AUTHORIZED','解除锁定需要用户明确说明准确对象',422)
        elif field in {'allow_overclock','power_mode','allow_discrete_gpu','require_integrated_graphics'}:
            # Safety-sensitive mode changes go through an authenticated structured
            # revision/clarification, rather than accepting an inferred boolean.
            raise StateError('STRUCTURED_CONFIRMATION_REQUIRED','请先确认供电或显卡配置模式',422)
        payload[field]=change.value
        path='/'+field
        payload['field_provenance']={k:v for k,v in payload['field_provenance'].items() if k!=path and not k.startswith(path+'/')}
        payload['field_provenance'][path]={'source_kind':'explicit_user','source_span':span}
    return RequirementDraft.model_validate(payload)


def build_write_tools(*, store, actions, optimizer, user_state, state, request, source_text):
    async def revise(ctx,data):
        if state.data.get('saved_version_id'):
            raise StateError('ALREADY_COMMITTED','本次方案已保存；新需求请发起新操作')
        existing=await user_state.get_requirement(ctx.user_id,ctx.requirement_id)
        if existing['revision']['id']!=ctx.requirement_revision_id:raise AgentStop('REQUIREMENT_CHANGED')
        try:
            draft=apply_changes(existing['revision']['payload'],data.changes,source_text,state.observed_ids)
        except ValidationError as error:
            return ToolResult(status='error',error=ToolError(code='INVALID_REQUIREMENT_CHANGE',
                message='需求变更未通过输入校验',details={'validation_errors':validation_error_locations(error,RequirementDraft.model_fields)}),
                requirement_revision_id=ctx.requirement_revision_id)
        except StateError as error:
            if error.code != 'STORAGE_TYPE_SOURCE_MISMATCH':
                raise
            return ToolResult(status='error', error=ToolError(code=error.code, message=error.message,
                details={'recovery_action':'保留当前存储类型要求，去掉未获授权的类型变更，按现有需求继续。'}),
                requirement_revision_id=ctx.requirement_revision_id)
        before=RequirementDraft.model_validate(existing['revision']['payload'])
        if all(getattr(draft,change.field)==getattr(before,change.field) for change in data.changes):
            raise StateError('NO_REQUIREMENT_CHANGE','这些需求已在当前修订中，无需再次更新')
        for p in draft.field_provenance.values():
            if p.source_span:p.message_id=ctx.source_message_id
        preview=action(ctx,'requirement_revise',summary={'changed_fields':[x.field for x in data.changes]})
        async def commit():
            moved=await store.handoff(ctx,draft,state)
            state.data['continuation_run_id']=str(moved['run_id'])
            state.data['terminal_action']='requirement_revise'
            return action(ctx,'requirement_revise',str(moved['run_id']),{'changed_fields':[x.field for x in data.changes]})
        return PreparedAction(preview,commit,terminal=True)

    async def clarify(ctx,data):
        preview=action(ctx,'clarification_present',summary={'question':data.question,'field':data.field},status='needs_clarification')
        async def commit():
            q=await actions.clarify(ctx,data.field,data.question)
            state.data['terminal_action']='clarification_present'
            return action(ctx,'clarification_present',str(q['id']),{'question':data.question,'field':data.field},'needs_clarification')
        return PreparedAction(preview,commit,terminal=True)

    async def preference(ctx,data):
        _explicit(source_text,data.source_span)
        if data.state=='revoked':
            if (not re.search(r'忘记|删除|撤销|取消.*偏好|forget|delete|remove',data.source_span,re.I)
                or _negated(source_text,data.source_span,r'忘记|删除|撤销|forget|delete|remove')):
                raise StateError('EXPLICIT_MEMORY_REQUIRED','删除偏好需要当前用户明确要求',422)
            names={'color':('颜色','配色','color'),'noise_preference':('噪声','静音','声音','noise'),
                'preferred_brands':('品牌','brand'),'excluded_brands':('品牌','brand'),
                'upgrade_preference':('升级','upgrade')}
            if not any(word in data.source_span.casefold() for word in names[data.key]):
                raise StateError('PREFERENCE_SOURCE_MISMATCH','删除范围与用户原文不一致',422)
        elif not re.search(r'以后|今后|长期|一直|记住|always|from now|remember',data.source_span,re.I):
            raise StateError('EXPLICIT_MEMORY_REQUIRED','本次偏好不自动变成长期记忆',422)
        if _negated(source_text,data.source_span,r'记住|保存|记录|remember|save'):
            raise StateError('EXPLICIT_MEMORY_REQUIRED','用户没有授权保存长期偏好',422)
        if re.search(r'(?:这次|本次|今天|暂时|this time|for now)[^，。；;!?]{0,6}(?:记住|保存|记录|remember|save)',data.source_span,re.I):
            raise StateError('EXPLICIT_MEMORY_REQUIRED','临时偏好不写入长期记忆',422)
        values=data.value if isinstance(data.value,list) else [data.value]
        aliases={'quiet':('安静','静音','quiet'),'balanced':('均衡','balanced'),
                 'performance':('性能优先','performance')}
        if data.state=='active' and any(not isinstance(value,str) or not any(term.casefold() in data.source_span.casefold()
                for term in aliases.get(value,(value,))) for value in values):
            raise StateError('PREFERENCE_SOURCE_MISMATCH','偏好值与用户原文不一致',422)
        if data.state=='active' and data.key=='excluded_brands' and not re.search(r'不要|排除|不选|不买|avoid|exclude|not',data.source_span,re.I):
            raise StateError('PREFERENCE_SOURCE_MISMATCH','用户未明确排除这些品牌',422)
        if data.state=='active' and data.key=='preferred_brands' and re.search(r'不要|排除|不选|不买|avoid|exclude',data.source_span,re.I):
            raise StateError('PREFERENCE_SOURCE_MISMATCH','否定品牌不能记录为偏爱',422)
        preview=action(ctx,'preference_update',summary={'key':data.key,'value':data.value,'state':data.state})
        async def commit():
            row=await actions.preference(ctx,data)
            state.data.setdefault('preference_updates',[]).append({'key':data.key,'value':data.value,'reference':str(row['id']),'state':data.state})
            return action(ctx,'preference_update',str(row['id']),{'key':data.key,'value':data.value,'state':data.state})
        return PreparedAction(preview,commit)

    pending_previews={}
    review_projections={}

    async def solve(ctx,data):
        if state.data.get('saved_version_id'):raise StateError('ALREADY_COMMITTED','本次已保存方案，请开启明确的新操作')
        replace=request.mode=='replace'
        if request.build_id is None or request.mode not in {'generate','replace'}:
            raise StateError('WRITE_NOT_AUTHORIZED','当前请求没有授权生成或换件',422)
        if request.mode=='replace' and not request.replace_slot_keys:
            raise StateError('WRITE_NOT_AUTHORIZED','换件范围未确认',422)
        max_results = data.max_results if replace else max(2, data.max_results)
        args=OptimizeRequest(expected_requirement_revision_id=ctx.requirement_revision_id,
            expected_build_version_id=request.expected_build_version_id,build_id=request.build_id,
            replace_slot_keys=request.replace_slot_keys if replace else [],max_results=max_results)
        state.phase='solving'
        extra={'trusted_run_id':ctx.run_id} if ctx.actor_type=='automation' and ctx.effect_policy=='save_only' else {}
        publisher=getattr(store,'publish_business_activity',None)
        if publisher is not None:
            async def progress(stage,status,*,category=None,counts=None):
                return await publisher(ctx,stage,status,category=category,counts=counts)
            extra['progress']=progress
        preview_key=(ctx.run_id,ctx.requirement_revision_id,data.review_attempt,max_results)
        if data.selected_solution_sha256 is None:
            if state.data.get('build_preview_calls',0)>=3:
                raise StateError('REVIEW_LIMIT','已达到本次比较次数，请保留已有候选或调整需求',422)
            state.data['build_preview_calls']=state.data.get('build_preview_calls',0)+1
            result,snapshot=await optimizer.preview(ctx.user_id,ctx.requirement_id,args,**extra)
            pending_previews[preview_key]=(result,snapshot)
        else:
            cached=pending_previews.get(preview_key)
            if cached is None:
                raise StateError('PREVIEW_EXPIRED','请先重新获取并审阅本次候选，再确认保存',422)
            result,snapshot=cached
        proposals=result.get('solutions',[])+result.get('conditional_candidates',[])
        if not proposals:
            state.data['solver_result']={'has_candidate':False,'status':result['status'],
                'missing':result.get('missing',[])[:20]}
            preview=action(ctx,'build_replace' if replace else 'build_generate',
                summary=state.data['solver_result'],status='partial')
            async def no_write():return preview
            return PreparedAction(preview,no_write)
        if data.selected_solution_sha256 is None:
            # Project factual, bounded candidate records; never expose raw source
            # metadata or permit model-authored prices/specifications at commit.
            targets=getattr(snapshot,'diagnostics',{}).get('replacement_targets',[]) if replace else []
            target_categories={target['category'] for target in targets}
            candidates=[]
            for proposal in proposals[:3]:
                item={key:proposal[key] for key in ('solution_sha256','total_minor','result_kind',
                    'budget_fit','objective_dimensions','matched_profiles','public_presentation','confirmation_items',
                    'quality_review','reference_capacity') if key in proposal}
                records=[]
                replacement_items=[]
                for selection in proposal.get('selections',[])[:32]:
                    record=dict(selection)
                    if hasattr(snapshot,'candidates'):
                        candidate=next((c for c in snapshot.candidates if c.key==selection.get('key')),None)
                        if candidate is not None:
                            specs=dict(candidate.specs)
                            extra_specs=specs.pop('extra_specs',None)
                            if isinstance(extra_specs,dict):
                                for field in ('lighting','rgb','release_year'):
                                    if field in extra_specs:
                                        specs.setdefault(field,extra_specs[field])
                            record.update(product_id=str(candidate.product_id),name=candidate.name,category=candidate.category,
                                specs=specs,unit_price_minor=candidate.unit_price_minor)
                            if candidate.category in target_categories and not candidate.source.get('baseline_item'):
                                replacement_items.append({key:record[key] for key in
                                    ('category','product_id','name','installed_quantity')})
                    records.append(record)
                item['items']=records
                if targets:item['replacement_items']=replacement_items
                candidates.append(item)
            summary={'has_candidate':True,'review_required':True,'review_attempt':data.review_attempt,
                     'candidates':candidates,'omitted_candidate_count':0,
                     'instruction':'核对用途、整机均衡、已有确认条件和取舍；根据用户要求比较已知配件规格、价格及性能变化，support 表示侧重其他配件的取舍。选定后原样提交指纹保存。未保存前不得声称配置已生成。候选过多时仅返回输出限额内的完整候选，不得采用未展示的指纹。'}
            if targets:
                summary['replacement_targets']=targets
                summary['instruction']+=' 判断是否换成不同型号时，用原配置的 replacement_targets 对照每个候选的 replacement_items。不同候选之间使用相同替代型号，仍可能满足更换要求。'
            # SQL specifications contain UUID/Decimal values. Retain exactly the
            # JSON projection sent to the model, not database-native objects that
            # pass ToolResult serialization but cannot enter a durable checkpoint.
            while True:
                preview=ToolResult.model_validate(action(ctx,'build_replace' if replace else 'build_generate',
                    summary=summary).model_dump(mode='json'))
                if len(json.dumps(preview.model_dump(mode='json'),ensure_ascii=False,allow_nan=False).encode())<=BUILD_REVIEW_MAX_OUTPUT_BYTES:
                    break
                # Keep projected specifications and conditions intact; omit
                # only whole alternatives at this review boundary.
                if len(candidates)<=1:
                    raise StateError('REVIEW_OUTPUT_TOO_LARGE','单个候选的完整审阅资料超出工具输出限额',422)
                candidates.pop()
                summary['omitted_candidate_count']+=1
            candidates=preview.data['summary']['candidates']
            review_projections[preview_key]=candidates
            async def reviewed_preview():
                state.data.pop('solver_result',None)
                state.data['review_candidates']=candidates
                state.data['build_review']={'review_attempt':data.review_attempt,
                    'max_results':max_results,'attempt_id':str(ctx.attempt_id),
                    'candidate_hashes':[p['solution_sha256'] for p in candidates]}
                if targets:
                    state.data['build_review']['replacement_targets']=preview.data['summary']['replacement_targets']
                state.phase='checking';state.progress_generation+=1
                return preview
            return PreparedAction(preview,reviewed_preview)
        observed={p['solution_sha256'] for p in review_projections.get(preview_key,[])}
        selected=next((p for p in proposals[:3] if p['solution_sha256']==data.selected_solution_sha256
                       and p['solution_sha256'] in observed),None)
        if selected is None:raise StateError('SOLUTION_NOT_OBSERVED','只能采用本轮已审阅候选',422)
        args=args.model_copy(update={'expected_solution_sha256':selected['solution_sha256'],
            'selected_result_index':proposals.index(selected)})
        summary={'has_candidate':True,'total_minor':selected['total_minor'],'currency':'CNY',
                 'solution_sha256':selected['solution_sha256'],'reviewed':True}
        preview=action(ctx,'build_replace' if replace else 'build_generate',summary=summary)
        async def commit():
            state.phase='committing'
            saved=await optimizer.writes.commit(ctx.user_id,ctx.run_id,ctx.worker_id,ctx.fencing_token,
                request.build_id,args,snapshot,result,finish_run=False)
            ref=saved['version_id']
            if not ref:raise StateError('COMMIT_FAILED','方案未保存')
            state.data['saved_version_id']=ref
            state.data['saved_build_facts']=summary|{'items':next((p['items'] for p in review_projections.get(preview_key,[]) if p['solution_sha256']==selected['solution_sha256']),[])}
            state.phase='checking';state.progress_generation+=1
            return action(ctx,'build_replace' if replace else 'build_generate',ref,summary)
        return PreparedAction(preview,commit)

    async def cancel(ctx,data):
        if not re.search(r'取消|停止|cancel|stop',source_text,re.I) or _negated(source_text,source_text,r'取消|停止|cancel|stop'):
            raise StateError('WRITE_NOT_AUTHORIZED','取消必须由当前用户明确提出',422)
        async def commit():
            await store.runs.cancel(ctx.user_id,ctx.run_id)
            state.data['terminal_action']='run_cancel'
            return action(ctx,'run_cancel')
        return PreparedAction(action(ctx,'run_cancel'),commit,terminal=True)

    definitions=[
        ('requirement_revise','仅依据本次用户原文修订需求；预算用整数分。修订后交接新运行，禁止沿用旧版本。',Revise,revise,'requirement:write',90),
        ('clarification_present','信息不足时提出一个问题，等待用户回答。不能代替用户回答。',Clarify,clarify,'requirement:write',15),
        ('preference_update','仅用户明确要求长期记住时保存偏好。临时偏好请修订当前需求。',Preference,preference,'preference:write',15),
        ('build_generate','先返回确定性求解候选，审阅后带selected_solution_sha256确认保存；模型不提交价格、兼容或候选分数。',Solve,solve,'build:write',45),
        ('build_replace','仅在授权换件范围内先预览，审阅后带selected_solution_sha256确认保存新版本。',Solve,solve,'build:write',45),
        ('run_cancel','取消本次运行，不执行后续写入。',Empty,cancel,'run:cancel',15)]
    return [ToolDefinition(name,desc,model,ACTION_SCHEMA,fn,permissions=frozenset({permission}),
                side_effect=True,timeout_seconds=timeout) for name,desc,model,fn,permission,timeout in definitions
            if name not in {'build_generate','build_replace'} or name==('build_replace' if request.mode=='replace' else 'build_generate')]
