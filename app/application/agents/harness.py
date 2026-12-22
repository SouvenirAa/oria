"""Ordered tool boundaries. Domain commits retain their own transaction guards."""
import asyncio
from datetime import datetime, timezone
import json
from uuid import UUID

from jsonschema import Draft202012Validator, ValidationError as SchemaError
from pydantic import ValidationError

from app.domain.agent_contracts import (AgentContext, AgentPolicy, AgentState, AgentStop,
    PreparedAction, ToolCall, ToolError, ToolResult, validation_error_locations)
from app.domain.state_contracts import StateError, canonical_hash
from app.domain.read_contracts import ReadError


FORBIDDEN_KEYS = frozenset({'user_id','owner_id','trusted_context','fencing_token',
    'skip_check','score_override','compatibility_passed','api_key','authorization'})

READ_RECOVERY_ACTIONS = {
    'catalog_search': '用准确型号或料号改写关键词，或加上必要筛选条件并调小 limit。已取得准确商品 ID 时可按 ID 查商品。',
    'knowledge_search': '把问题缩小到一个型号和一个规格，调小 limit。已取得证据 ID 时可直接回查原文。',
    'product_read': '每次只查询一个已经确认的商品 ID，或依据已取得的商品规格继续。',
    'price_read': '每次只查一个已经确认的商品 ID。沿用已取得且仍适用的报价，缺少报价时明确说明。',
    'benchmark_read': '每次只查一个已经确认的商品 ID。沿用已取得的同口径跑分，缺少数据时明确说明。',
    'evidence_read': '改用已经取得且能支撑结论的其他证据，或重新缩小检索范围。资料不足时明确说明。',
}


class _OutputTooLarge(ValueError):
    pass


def _has_forbidden(value):
    if isinstance(value, dict):
        return any(k.casefold() in FORBIDDEN_KEYS or _has_forbidden(v) for k,v in value.items())
    return isinstance(value, list) and any(_has_forbidden(v) for v in value)


def _error(ctx, code, message, *, retryable=False, details=None):
    return ToolResult(status='error',error=ToolError(code=code,message=message,
        retryable=retryable,details=details or {}),requirement_revision_id=ctx.requirement_revision_id)


class Harness:
    def __init__(self, registry, audit, policy=None):
        self.policy=policy or AgentPolicy()
        self.audit=audit
        self.registry={d.name:d for d in registry}
        if len(self.registry)!=len(registry):raise ValueError('Duplicate tool definition')
        for definition in registry:
            Draft202012Validator.check_schema(definition.output_schema)
            if definition.input_model.model_config.get('extra')!='forbid':
                raise ValueError('Tool inputs must forbid extra fields')
        self._calls={};self._writes={};self._write_locks={};self._read_slots={}

    def allowed(self, ctx, state):
        return [d for d in sorted(self.registry.values(),key=lambda d:d.name)
                if ctx.capability=='pc_diy' and d.permissions<=ctx.permissions and state.phase in d.allowed_phases]

    async def _guard(self,ctx):
        ids=(ctx.user_id,ctx.conversation_id,ctx.run_id,ctx.attempt_id,ctx.requirement_id,
             ctx.requirement_revision_id)
        source_valid=(isinstance(ctx.source_message_id,UUID) if ctx.actor_type!='automation' else
            ctx.source_message_id is None and isinstance(ctx.source_occurrence_id,UUID) and ctx.effect_policy in {'save_only','control_only'})
        if (not all(isinstance(v,UUID) for v in ids) or not ctx.worker_id
                or not source_valid
                or type(ctx.fencing_token) is not int or ctx.fencing_token<1
                or ctx.deadline_at.tzinfo is None):raise AgentStop('INVALID_TRUSTED_CONTEXT')
        if datetime.now(timezone.utc)>=ctx.deadline_at:raise AgentStop('DEADLINE_EXCEEDED')
        await self.audit.guard(ctx)

    def _read_recovery_action(self, ctx, state, definition):
        action = READ_RECOVERY_ACTIONS.get(definition.name)
        if (not action or not self.policy.read_recovery or definition.side_effect
                or state.data.get('_harness_read_recovery_used')
                or datetime.now(timezone.utc) >= ctx.deadline_at):
            return None
        state.data['_harness_read_recovery_used'] = True
        return action

    def _validate_output(self, definition, ctx, parsed, value):
        value=ToolResult.model_validate(value)
        if value.requirement_revision_id not in (None,ctx.requirement_revision_id):
            raise ValueError('Output bound to a different requirement')
        encoded=json.dumps(value.model_dump(mode='json'),ensure_ascii=False,allow_nan=False).encode()
        if len(encoded)>definition.max_output_bytes:raise _OutputTooLarge('Output exceeds bounded contract')
        if value.status!='error':
            Draft202012Validator(definition.output_schema).validate(value.data)
            if definition.assert_output:definition.assert_output(ctx,parsed,value)
        return value

    async def invoke(self,ctx:AgentContext,call:ToolCall,state:AgentState):
        if state.tool_calls>=self.policy.max_tool_calls:raise AgentStop('TOOL_BUDGET_EXHAUSTED')
        state.tool_calls+=1
        try:call=ToolCall.model_validate(call)
        except ValidationError:return _error(ctx,'INVALID_ARGUMENT','工具调用协议不符合合同')
        definition=self.registry.get(call.name)
        if definition is None:
            await self._guard(ctx)
            input_hash=canonical_hash({'tool':call.name,'arguments':call.arguments,
                                      'revision':str(ctx.requirement_revision_id)})
            result=_error(ctx,'TOOL_NOT_ALLOWED','当前运行没有该工具')
            try:
                cached=await self.audit.start(ctx,call,input_hash)
                if cached is not None:return ToolResult.model_validate(cached)
                await self.audit.finish(ctx,call,input_hash,result)
            except StateError as exc:
                return _error(ctx,exc.code,'调用审计拒绝本次操作',retryable=exc.retryable)
            return result
        try:
            if _has_forbidden(call.arguments):raise ValueError('Trusted fields are not tool arguments')
            encoded=json.dumps(call.arguments,ensure_ascii=False,allow_nan=False)
            parsed=definition.input_model.model_validate_json(encoded,strict=True)
        except ValidationError as error:
            return _error(ctx,'INVALID_ARGUMENT','工具参数不符合合同',details={'validation_errors':
                validation_error_locations(error,set(definition.input_model.model_fields)|{'field','value','source_span'})})
        except (ValueError,TypeError):
            return _error(ctx,'INVALID_ARGUMENT','工具参数不符合合同')
        if ctx.capability!='pc_diy' or not definition.permissions<=ctx.permissions:
            return _error(ctx,'FORBIDDEN','当前能力或权限不允许调用该工具')
        if state.phase not in definition.allowed_phases:
            return _error(ctx,'INVALID_PHASE','当前阶段不允许调用该工具')
        lock=(self._write_locks.setdefault(ctx.run_id,asyncio.Lock()) if definition.side_effect else
              self._read_slots.setdefault(ctx.run_id,asyncio.Semaphore(self.policy.max_parallel_reads)))
        async with lock:
            return await self._invoke(ctx,call,state,definition,parsed)

    async def _invoke(self,ctx,call,state,definition,parsed):
        await self._guard(ctx)
        input_hash=canonical_hash({'tool':call.name,'arguments':parsed.model_dump(mode='json'),
                                  'revision':str(ctx.requirement_revision_id)})
        call_key=(ctx.run_id,call.id)
        cached=self._calls.get(call_key)
        if cached:
            if cached[0]!=input_hash:return _error(ctx,'IDEMPOTENCY_CONFLICT','调用ID对应不同参数')
            return cached[1]
        write_key=(ctx.run_id,call.name,input_hash)
        if definition.side_effect and write_key in self._writes:
            result=self._writes[write_key];self._calls[call_key]=(input_hash,result)
            return result
        # Call IDs are deliberately absent: renaming a repeated request is not progress.
        loop_key=canonical_hash([input_hash,state.progress_generation])
        tracking=state.data.setdefault('_harness_loop',{})
        previous=tracking.get('previous')
        count=tracking.get('count',0)+1 if previous==loop_key else 1
        tracking.update(previous=loop_key,count=count)
        recovery = None
        if count>self.policy.max_identical_calls:
            action = self._read_recovery_action(ctx, state, definition)
            if action is None:
                raise AgentStop('NO_PROGRESS')
            recovery = _error(ctx, 'NO_PROGRESS', '已拦截重复的只读请求，请换一种方式完成原任务',
                              details={'recovery_action': action})
        try:cached=await self.audit.start(ctx,call,input_hash)
        except StateError as exc:
            return _error(ctx,exc.code,'调用审计或幂等检查拒绝本次操作',retryable=exc.retryable)
        if cached is not None:
            result=self._validate_output(definition,ctx,parsed,cached)
            self._calls[call_key]=(input_hash,result)
            if definition.side_effect:self._writes[write_key]=result
            return result
        if recovery is not None:
            await self.audit.finish(ctx, call, input_hash, recovery)
            self._calls[call_key] = (input_hash, recovery)
            return recovery
        terminal=False;committed=False
        try:
            remaining=(ctx.deadline_at-datetime.now(timezone.utc)).total_seconds()
            async with asyncio.timeout(max(0,min(definition.timeout_seconds,remaining))):
                pending=await definition.execute(ctx,parsed)
                if definition.side_effect and not isinstance(pending,PreparedAction) and not (
                        isinstance(pending,ToolResult) and pending.status=='error'):
                    raise ValueError('Writes require a validated prepared action')
                if isinstance(pending,PreparedAction):
                    if not definition.side_effect:raise ValueError('Read tool cannot commit an action')
                    self._validate_output(definition,ctx,parsed,pending.result)
                    await self._guard(ctx)
                    terminal=pending.terminal
                    result=await pending.commit()
                    committed=True
                else:result=pending
                result=self._validate_output(definition,ctx,parsed,result)
                if not terminal:await self._guard(ctx)
        except asyncio.CancelledError:
            result=_error(ctx,'CANCELLED','工具调用已取消')
            await asyncio.shield(self.audit.finish(ctx,call,input_hash,result,terminal=terminal))
            raise
        except AgentStop:
            result=_error(ctx,'STALE_RUN','运行已失去继续执行资格')
            await self.audit.finish(ctx,call,input_hash,result,terminal=terminal)
            raise
        except TimeoutError:
            details = {'side_effect_may_have_committed': bool(definition.side_effect)}
            action = self._read_recovery_action(ctx, state, definition)
            if action is not None:
                details['recovery_action'] = action
            result=_error(ctx,'TIMEOUT','工具未在预算内完成；未将超时解释为没有商品',
                details=details)
        except (ReadError,StateError) as exc:
            result=_error(ctx,exc.code,'业务服务拒绝本次工具操作',retryable=exc.retryable)
        except _OutputTooLarge:
            details = {'already_committed': committed}
            action = self._read_recovery_action(ctx, state, definition)
            if action is not None:
                details['recovery_action'] = action
            result = _error(ctx, 'OUTPUT_CONTRACT_REJECTED', '工具结果未通过合同校验', details=details)
        except (ValueError,TypeError,SchemaError,ValidationError):
            result=_error(ctx,'OUTPUT_CONTRACT_REJECTED','工具结果未通过合同校验',
                          details={'already_committed':committed})
        except OSError:
            result=_error(ctx,'DEPENDENCY_UNAVAILABLE','工具依赖暂不可用')
        except Exception:
            result=_error(ctx,'INTERNAL_TOOL_ERROR','工具执行未完成；未返回成功结果',
                          details={'side_effect_may_have_committed':bool(definition.side_effect)})
        await self.audit.finish(ctx,call,input_hash,result,terminal=terminal)
        self._calls[call_key]=(input_hash,result)
        # A failed/unknown write is not a harmless retry. Its operation must be
        # reconciled by the durable application boundary, never auto-replayed.
        if definition.side_effect:self._writes[write_key]=result
        return result

    async def invoke_many(self,ctx,calls,state):
        results=[];reads=[]
        async def drain():
            if reads:
                batch=await asyncio.gather(*(self.invoke(ctx,c,state) for c in reads),return_exceptions=True)
                reads.clear()
                error=next((v for v in batch if isinstance(v,BaseException)),None)
                if error is not None:raise error
                results.extend(batch)
        for raw in calls:
            try:call=ToolCall.model_validate(raw)
            except ValidationError:
                await drain();results.append(await self.invoke(ctx,raw,state));continue
            definition=self.registry.get(call.name)
            if definition and not definition.side_effect:reads.append(call)
            else:
                await drain();results.append(await self.invoke(ctx,call,state))
        await drain()
        return results
