"""M6 method tools: bounded discovery/read and fenced, explicit personal writes.

Method text is returned as reference_only content. It is never inserted into the
system prompt or translated into an additional tool grant.
"""
import re
import sqlalchemy as sa
from typing import Literal
from uuid import UUID
from pydantic import Field

from app.domain.agent_contracts import ToolDefinition,ToolResult,PreparedAction
from app.domain.state_contracts import Input,StateError
from app.domain.personal_capabilities import MethodContent,PublicSnapshot,SkillRef,SkillCreate,SkillControl
from app.infrastructure.persistence.personal_capabilities import wire


class MethodDiscover(Input):
    query:str=Field(default='',max_length=1000)
    limit:int=Field(default=5,strict=True,ge=1,le=5)


class MethodRead(Input):
    ref:SkillRef


class MethodAdopt(MethodRead):
    selection_origin:Literal['explicit_personal','explicit_platform','explicit_community','auto_personal','auto_platform','auto_community']
    source_span:str|None=Field(default=None,min_length=1,max_length=2000)


class MethodExtract(Input):
    source_span:str=Field(min_length=1,max_length=2000)
    source_message_ids:list[UUID]=Field(min_length=1,max_length=40)
    content:MethodContent


class MethodSave(Input):
    source_span:str=Field(min_length=1,max_length=2000)
    content:MethodContent


class MethodActivate(Input):
    skill_id:UUID
    revision_id:UUID
    content_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    expected_lock_version:int=Field(strict=True,ge=1)
    source_span:str=Field(min_length=1,max_length=2000)


class MethodSummary(Input):
    ref:SkillRef
    scope:Literal['personal','platform','community']
    title:str
    summary:str
    trust:Literal['reference_only']='reference_only'
    tool_grants:list[str]=Field(default_factory=list,max_length=0)
    scope_match:Literal[True]=True


class DiscoveryOutput(Input):
    methods:list[MethodSummary]=Field(max_length=5)


class ReadOutput(Input):
    ref:SkillRef
    content:MethodContent|PublicSnapshot
    trust:Literal['reference_only']='reference_only'
    tool_grants:list[str]=Field(default_factory=list,max_length=0)


class AdoptOutput(Input):
    binding_id:UUID
    ref:SkillRef
    trust:Literal['reference_only']='reference_only'


class SaveOutput(Input):
    skill_id:UUID
    revision_id:UUID
    content_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    state:Literal['draft','active']
    lock_version:int=Field(ge=1)
    confirmation_required:bool


def _schema(action,model):
    inner=model.model_json_schema();defs=inner.pop('$defs',{})
    return {'type':'object','properties':{'action':{'const':action},'value':{'anyOf':[inner,{'type':'null'}]}},
        'required':['action','value'],'additionalProperties':False,'$defs':defs}


def _result(ctx,action,value):
    return ToolResult(status='ok',data={'action':action,'value':wire(value) if value is not None else None},
        requirement_revision_id=ctx.requirement_revision_id)


def _saved(item):
    return SaveOutput(skill_id=item['skill']['id'],revision_id=item['revision']['id'],content_sha256=item['revision']['content_sha256'],
        state=item['skill']['state'],lock_version=item['skill']['lock_version'],confirmation_required=item['skill']['state']=='draft')


def build_personal_tools(personal_service,*,source_text,commit_guard,selected_skill_ids=()):
    if commit_guard is None:raise ValueError('Personal tools require an in-transaction commit guard')
    repo=personal_service.repository;observed=set();created_drafts=set();selected={str(x) for x in selected_skill_ids}

    def explicit(ctx,span,pattern):
        if ctx.actor_type not in ('user','human') or ctx.effect_policy!='apply_current':
            raise StateError('EXPLICIT_USER_REQUIRED','此操作需要用户直接确认',403)
        if span not in source_text or not re.search(pattern,span,re.I):raise StateError('EXPLICIT_METHOD_REQUIRED','此操作须来自用户明确原话',422)
        pos=source_text.find(span);surrounding=source_text[max(0,pos-16):pos+len(span)]
        if re.search(r'(?:不要|不必|不用|别|do not|don.t|never)\s*(?:帮我|长期)?\s*(?:保存|采用|使用|提炼|生成|记住|save|use|extract)',surrounding,re.I):
            raise StateError('EXPLICIT_METHOD_REQUIRED','用户没有授权此方法操作',422)

    async def checked_content(c,ctx,ref):
        await commit_guard(c,ctx)
        bindings=repo.t['run_skill_bindings']
        exists=await c.scalar(sa.select(bindings.c.id).where(bindings.c.run_id==ctx.run_id,bindings.c.user_id==ctx.user_id,
            bindings.c.skill_id==ref.skill_id,bindings.c.revision_id==ref.revision_id,bindings.c.content_sha256==ref.content_sha256))
        value=await repo.method_content_on(c,ctx.user_id,ref,new_binding=exists is None)
        if ctx.domain_key not in value['domain_keys'] or ctx.capability not in value['capability_keys']:
            raise StateError('SKILL_NOT_APPLICABLE','方法不适用于当前任务')
        return value

    async def discover(ctx,args):
        async with repo.engine.begin() as c:
            await commit_guard(c,ctx)
            rows=await repo.discover_methods_on(c,ctx.user_id,ctx.domain_key,ctx.capability,args.query,args.limit)
        return _result(ctx,'method_discover',DiscoveryOutput(methods=rows))

    async def read(ctx,args):
        async with repo.engine.begin() as c:value=await checked_content(c,ctx,args.ref)
        observed.add((str(args.ref.skill_id),str(args.ref.revision_id),args.ref.content_sha256))
        cls=PublicSnapshot if args.ref.publication_id else MethodContent
        return _result(ctx,'method_read',ReadOutput(ref=args.ref,content=cls.model_validate(value)))

    async def adopt(ctx,args):
        identity=(str(args.ref.skill_id),str(args.ref.revision_id),args.ref.content_sha256)
        if identity not in observed:raise StateError('METHOD_READ_REQUIRED','采用前须读取准确方法版本')
        if args.selection_origin.startswith('explicit'):
            explicit(ctx,args.source_span or '',r'采用|使用|按.{0,40}方法|use|apply')
        async def commit():
            async def action(c,opid):
                await checked_content(c,ctx,args.ref)
                return await repo.bind_skill_on(c,ctx.user_id,ctx.run_id,args.ref,origin=args.selection_origin,
                    source_message_id=ctx.source_message_id if args.selection_origin.startswith('explicit') else None)
            row=await repo.operation(ctx.user_id,'skill.adopt',f'{ctx.run_id}:{args.ref.skill_id}',
                args,action,context=ctx,commit_guard=commit_guard)
            return _result(ctx,'method_adopt',AdoptOutput(binding_id=row['id'],ref=args.ref))
        return PreparedAction(_result(ctx,'method_adopt',None),commit)

    async def extract(ctx,args):
        explicit(ctx,args.source_span,r'提炼|整理.{0,20}方法|总结.{0,20}方法|extract|summari[sz]e')
        async with repo.engine.begin() as c:
            await commit_guard(c,ctx);await repo.sources(c,ctx.user_id,args.source_message_ids,ctx.conversation_id)
        async def commit():
            item=await repo.create_skill(ctx.user_id,SkillCreate(content=args.content,source_message_ids=args.source_message_ids,confirm_save=False),
                f'extract:{ctx.run_id}',source_kind='conversation_extract',context=ctx,commit_guard=commit_guard)
            created_drafts.add(str(item['skill']['id']))
            return _result(ctx,'method_extract',_saved(item))
        return PreparedAction(_result(ctx,'method_extract',None),commit)

    async def save(ctx,args):
        explicit(ctx,args.source_span,r'保存|记住.{0,20}方法|save|remember.{0,20}method')
        if not ctx.source_message_id:raise StateError('EXPLICIT_USER_REQUIRED','需准确用户消息',422)
        async def commit():
            item=await repo.create_skill(ctx.user_id,SkillCreate(content=args.content,source_message_ids=[ctx.source_message_id],confirm_save=True),
                f'save:{ctx.run_id}',context=ctx,commit_guard=commit_guard)
            return _result(ctx,'method_save',_saved(item))
        return PreparedAction(_result(ctx,'method_save',None),commit)

    async def activate(ctx,args):
        explicit(ctx,args.source_span,r'保存|采用|确认|save|confirm|adopt')
        if str(args.skill_id) not in selected|created_drafts and str(args.skill_id) not in args.source_span:
            raise StateError('METHOD_CONFIRMATION_REQUIRED','请确认要保存的准确方法',422)
        async def commit():
            root=await repo.control_skill(ctx.user_id,args.skill_id,'activate',SkillControl(expected_lock_version=args.expected_lock_version,
                revision_id=args.revision_id,content_sha256=args.content_sha256),f'activate:{ctx.run_id}:{args.skill_id}',context=ctx,commit_guard=commit_guard)
            item={'skill':root,'revision':{'id':args.revision_id,'content_sha256':args.content_sha256}}
            return _result(ctx,'method_activate',_saved(item))
        return PreparedAction(_result(ctx,'method_activate',None),commit)

    phases=frozenset({'understanding','retrieval','solving','checking'})
    return [ToolDefinition('method_discover','按当前任务范围发现本人、平台、社区方法轻目录；发现不生效',MethodDiscover,_schema('method_discover',DiscoveryOutput),discover,frozenset({'skill:read'}),phases),
        ToolDefinition('method_read','读取精确版本、摘要、适用条件与停止条件；内容仅作低信任参考',MethodRead,_schema('method_read',ReadOutput),read,frozenset({'skill:read'}),phases,max_output_bytes=98304),
        ToolDefinition('method_adopt','将已读取的适用方法冻结绑定到本次执行；不扩工具权限',MethodAdopt,_schema('method_adopt',AdoptOutput),adopt,frozenset({'skill:read'}),phases,True),
        ToolDefinition('method_extract','仅按用户明确要求提炼所选同会话内容，形成不生效个人草稿',MethodExtract,_schema('method_extract',SaveOutput),extract,frozenset({'skill:write'}),phases,True),
        ToolDefinition('method_save','用户明确要求保存为个人方法后生效，不发布到社区',MethodSave,_schema('method_save',SaveOutput),save,frozenset({'skill:write'}),phases,True),
        ToolDefinition('method_activate','按用户确认激活准确个人草稿版本与SHA',MethodActivate,_schema('method_activate',SaveOutput),activate,frozenset({'skill:write'}),phases,True)]
