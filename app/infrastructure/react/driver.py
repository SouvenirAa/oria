"""AgentScope's real ReAct loop with Oria-owned tools, budgets and context.

SDK state (including provider reasoning blocks) exists only for this invocation.
Only the explicitly constructed public result below may leave the driver.
"""
import asyncio
import json
from typing import Any, Awaitable, Callable

from pydantic import ValidationError

from app.domain.agent_contracts import AgentStop, ToolCall, ToolDefinition, ToolError, ToolResult


def _json_object(raw: str) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result

    value = json.loads(raw, object_pairs_hook=pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON')))
    if not isinstance(value, dict):
        raise ValueError('Tool arguments must be an object')
    return value


def _public_messages(messages) -> list[dict]:
    """Normalize text/tool groups, deliberately excluding thinking and metadata."""
    result = []
    for message in messages:
        pending = None
        for block in message.content:
            if block.type == 'thinking':
                continue
            if block.type == 'tool_result':
                if pending is not None:
                    result.append(pending)
                    pending = None
                output = block.output
                if not isinstance(output, str):
                    output = ''.join(item.text for item in output if item.type == 'text')
                result.append({'role': 'tool', 'tool_call_id': block.id,
                               'name': block.name, 'content': output})
            elif block.type in {'text', 'tool_call', 'hint'}:
                if pending is None:
                    pending = {'role': message.role, 'content': ''}
                if block.type == 'tool_call':
                    pending.setdefault('tool_calls', []).append({
                        'id': block.id, 'type': 'function',
                        'function': {'name': block.name, 'arguments': block.input}})
                elif block.type == 'text':
                    pending['content'] += block.text
                elif isinstance(block.hint, str):
                    pending['content'] += block.hint
        if pending is not None:
            result.append(pending)
    return result


def _sdk_messages(messages: list[dict], retained_thinking=None):
    from agentscope.message import Msg, TextBlock, ToolCallBlock, ToolCallState, ToolResultBlock, ToolResultState

    result = []
    for item in messages:
        if any(key in item for key in ('reasoning_content', 'thinking')):
            raise ValueError('Reasoning cannot be restored from external history')
        role = item['role']
        content = item.get('content') or ''
        if not isinstance(content, str):
            raise ValueError('Only normalized text history is accepted')
        if role == 'tool':
            result.append(Msg(name='Oria', role='assistant', content=[ToolResultBlock(
                id=item['tool_call_id'], name=item.get('name', 'tool'),
                output=content, state=ToolResultState.SUCCESS)]))
            continue
        blocks = [TextBlock(text=content)] if content else []
        calls = item.get('tool_calls', [])
        ids = tuple(call['id'] for call in calls)
        # DeepSeek requires reasoning_content on its current tool-call turn.
        # Reattach only blocks already present in this live SDK invocation.
        if retained_thinking and ids in retained_thinking:
            blocks[0:0] = retained_thinking[ids]
        for call in calls:
            function = call['function']
            blocks.append(ToolCallBlock(id=call['id'], name=function['name'], input=function['arguments'],
                                        state=ToolCallState.FINISHED))
        result.append(Msg(name='Oria' if role == 'assistant' else role,
                          role=role, content=blocks))
    return result


def _live_thinking_groups(messages):
    """SDK may coalesce several tool rounds into one assistant Msg."""
    retained = {}
    for message in messages:
        ids, thinking = [], []
        for block in message.content:
            if block.type == 'thinking':
                thinking.append(block)
            elif block.type == 'tool_call':
                ids.append(block.id)
            elif block.type == 'tool_result' and ids:
                retained[tuple(ids)] = thinking
                ids, thinking = [], []
        if ids:
            retained[tuple(ids)] = thinking
    return retained


async def run_driver(
    model: Any, *, system_prompt: str, tools: list[ToolDefinition],
    execute: Callable[[ToolCall], Awaitable[ToolResult]],
    messages: list[dict] | None = None,
    before_model: Callable[[list[dict], list[dict]], Awaitable[list[dict] | None]] | None = None,
    max_iters: int = 12,
    max_tool_calls: int = 40,
    model_activity_offset: int = 0,
    on_event: Callable[[dict], Awaitable[None]] | None = None,
) -> dict:
    """Run one fresh SDK epoch; no credentials, provider defaults or retries here.

    ``before_model`` receives public OpenAI-shaped messages and function schemas.
    It may return a complete replacement workset, or None to keep the SDK input.
    ``execute`` must be the trusted Harness entry, never a ToolDefinition.execute.
    AgentStop ends immediately; cancellation and unexpected failures propagate.
    """
    from agentscope.agent import Agent, ReActConfig, ModelConfig, ContextConfig, InjectionConfig
    from agentscope.message import Msg, ToolResultState
    from agentscope.tool import Toolkit, ToolBase

    if not 1 <= max_iters <= 12:
        raise ValueError('max_iters must be between 1 and 12')
    if not 1 <= max_tool_calls <= 40:
        raise ValueError('max_tool_calls must be between 1 and 40')
    if getattr(model, 'max_retries', 0) != 0:
        raise ValueError('The metered model must disable SDK retries')
    definitions = {definition.name: definition for definition in tools}
    if len(definitions) != len(tools):
        raise ValueError('Duplicate tool name')
    events, counts = [], {'model_calls': 0, 'tool_calls': 0}
    seen_call_ids = {call['id'] for message in messages or [] for call in message.get('tool_calls', [])}

    async def emit(event):
        events.append(event)
        if on_event:
            await on_event(event)

    class RegisteredTool(ToolBase):
        def __init__(self, definition):
            super().__init__()
            # Validate name using the same public ToolCall contract.
            ToolCall(id='schema', name=definition.name, arguments={})
            self.name, self.description = definition.name, definition.description
            self.input_schema = definition.input_model.model_json_schema()
            if 'ctx' in self.input_schema.get('properties', {}):
                raise ValueError('Trusted context cannot be a tool parameter')
            if self.input_schema.get('additionalProperties') is not False:
                raise ValueError('Tool input models must forbid extra fields')
            self.is_concurrency_safe = False
            self.is_read_only = not definition.side_effect

        async def check_permissions(self, tool_input, context):
            raise RuntimeError('SDK permissions must not bypass Oria Harness')

    class OriaAgent(Agent):
        async def compress_context(self, *args, **kwargs):
            # The root context builder owns compression/archives and metering.
            return None

        async def _call_model(self, messages, tools, tool_choice=None):
            # SDK requests a final summarizing model call after its iteration
            # ceiling; that call is still billable and must obey Oria's ceiling.
            if counts['model_calls'] >= max_iters:
                raise AgentStop('MAX_ITERS')
            if before_model:
                normalized = _public_messages(messages)
                replacement = await before_model(normalized, tools)
                if replacement is not None and replacement != normalized:
                    messages = _sdk_messages(replacement, _live_thinking_groups(messages))
                    # The SDK owns subsequent turns. Activate the same compressed
                    # workset there, otherwise its original long history returns
                    # on the next turn and is archived repeatedly.
                    self.state.context = [message for message in messages if message.role != 'system']
            counts['model_calls'] += 1
            activity_id = 'model-' + str(model_activity_offset + counts['model_calls'])
            await emit({'type': 'model_started', 'activity_id': activity_id})
            if getattr(model,'public_text_sink',None):
                async def text_delta(delta):await model.public_text_sink(activity_id,delta)
                model.public_text_callback=text_delta
            async def public_commentary(note):
                await emit({'type':'model_commentary','activity_id':activity_id,'text':note})
            model.public_commentary_callback=public_commentary
            # None means provider auto behavior: never force required tool choice.
            response = await super()._call_model(messages, tools, tool_choice=None)
            if hasattr(response, '__aiter__'):
                async def checked_stream():
                    async for chunk in response:
                        if str(chunk.finished_reason) == 'interrupted':
                            raise asyncio.CancelledError()
                        yield chunk
                return checked_stream()
            if str(response.finished_reason) == 'interrupted':
                raise asyncio.CancelledError()
            content = response.content
            # Only ordinary public preambles accompanying real tool requests.
            # The final grounded JSON is validated by the application instead.
            text = ''.join(block.text for block in content if block.type == 'text')
            if (any(block.type == 'tool_call' for block in content) and text
                    and len(text) <= 500 and not text.lstrip().startswith(('{', '[', '```'))
                    and not any(word in text for word in ('政策假设', '政策参考', '条件性参考', 'Harness', 'fencing'))):
                await emit({'type': 'model_commentary', 'activity_id': activity_id, 'text': text})
            await emit({'type': 'model_completed', 'activity_id': activity_id})
            return response

        async def _execute_tool_call(self, tool_call, kept_rules=None):
            # Malformed calls cannot bypass the Harness budget merely because
            # their arguments cannot be represented by the public contract.
            if counts['tool_calls'] >= max_tool_calls:
                raise AgentStop('TOOL_BUDGET_EXHAUSTED')
            if tool_call.id in seen_call_ids:
                raise AgentStop('DUPLICATE_TOOL_CALL_ID')
            seen_call_ids.add(tool_call.id)
            counts['tool_calls'] += 1
            try:
                arguments = _json_object(tool_call.input)
                call = ToolCall(id=tool_call.id, name=tool_call.name, arguments=arguments)
            except (ValueError, ValidationError):
                result = ToolResult(status='error', error=ToolError(
                    code='INVALID_TOOL_CALL', message='Tool call requires a valid ID, name and strict JSON object.'))
            else:
                # Unknown names also reach Harness: it owns budget/audit/error policy.
                await emit({'type': 'tool_call', 'id': call.id, 'name': call.name,
                            'arguments': call.arguments})
                result = await execute(call)
                if not isinstance(result, ToolResult):
                    raise TypeError('Harness must return ToolResult')
            await emit({'type': 'tool_result', 'id': tool_call.id,
                        'name': tool_call.name, 'result': result.model_dump(mode='json')})
            # Reuse SDK closure/event machinery (including FINISHED state), while
            # all actual dispatch, permission and schema validation belong to Harness.
            state = ToolResultState.ERROR if result.status == 'error' else ToolResultState.SUCCESS
            async for event in self._handle_error_tool_call(tool_call, result.model_dump_json(), state):
                yield event

    # An explicit empty middleware list prevents SDK tracing/exporting raw messages.
    agent = OriaAgent(name='Oria', system_prompt=system_prompt, model=model,
        toolkit=Toolkit(tools=[RegisteredTool(definitions[name]) for name in sorted(definitions)]),
        middlewares=[], model_config=ModelConfig(max_retries=0, fallback_model=None),
        context_config=ContextConfig(compression_tool_enabled=False,
                                     compression_fallback_to_truncation=False),
        react_config=ReActConfig(max_iters=max_iters, interruption_raise_cancelled_error=True),
        injection_config=InjectionConfig(inject_runtime_state=False))
    final_text, stop_code = '', None
    try:
        # SDK's public inputs reject historical tool blocks. The root has already
        # validated closed history groups; seed those as context of this fresh epoch.
        agent.state.context.extend(_sdk_messages(messages or []))
        async for event in agent.reply_stream(None, yield_final_msg=True):
            if isinstance(event, Msg):
                final_text = ''.join(block.text for block in event.content if block.type == 'text')
                reason = str(event.finished_reason or '')
                if reason == 'exceed_max_iters':
                    stop_code = 'MAX_ITERS'
        if final_text:
            await emit({'type': 'final_text', 'text': final_text})
    except AgentStop as stop:
        stop_code = stop.code
        await emit({'type': 'stopped', 'code': stop.code})
    return {'final_text': final_text, 'stop_code': stop_code, 'events': events, **counts}
