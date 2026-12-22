"""Trusted adapters for existing tool registries. Models do not supply user or authorization IDs."""
import re
from uuid import UUID

from pydantic import Field
from app.domain.agent_contracts import ToolDefinition, ToolResult, PreparedAction
from app.domain.state_contracts import Input, StateError
from app.domain.identity_contracts import PreferenceControl, PreferenceWrite


class ReadPreferences(Input):
    pass


class ChangePreference(Input):
    preference_id: UUID
    source_span: str = Field(min_length=1, max_length=2000)
    control: PreferenceControl


def build_identity_tools(identity_service, *, source_text, selected_preference_ids=()):
    """Reuse the Harness prepare/commit boundary; repository rechecks the same run in its transaction."""
    schema = {'type': 'object', 'properties': {'action': {'type': 'string'}, 'summary': {'type': 'object'}},
        'required': ['action', 'summary'], 'additionalProperties': False}

    def result(ctx, action, value):
        return ToolResult(status='ok', data={'action': action, 'summary': value},
            requirement_revision_id=ctx.requirement_revision_id)

    async def read(ctx, data):
        value = await identity_service.list_preferences(ctx.user_id)
        value['preferences'] = [{k: v for k, v in f.items() if k != 'parser_identity'} for f in value['preferences']]
        return result(ctx, 'preferences_read', value)

    async def remember(ctx, data):
        span = data.source_text
        if span not in source_text or not re.search(r'记住|以后|今后|长期|remember|from now|always', span, re.I):
            raise StateError('EXPLICIT_MEMORY_REQUIRED', '只有明确要求长期记住才保存', 422)
        prefix = source_text[max(0, source_text.find(span) - 12):source_text.find(span) + len(span)]
        if re.search(r'(?:不要|不必|不用|别|do not|don.t|never)\s*(?:长期|帮我)?\s*(?:记住|保存|remember|save)', prefix, re.I):
            raise StateError('EXPLICIT_MEMORY_REQUIRED', '用户未授权保存偏好', 422)
        # A model-authored condition is a proposal, unlike a user's confirmed form edit.
        trusted = data.model_copy(update={'source_message_id': ctx.source_message_id, 'fact': None, 'facts': None})
        async def commit():
            value = await identity_service.save_preference(ctx.user_id, trusted,
                'memory:' + str(ctx.source_message_id), context=ctx)
            return result(ctx, 'preference_remember', value)
        return PreparedAction(result(ctx, 'preference_remember', {'state': 'prepared'}), commit)

    async def change(ctx, data):
        if data.source_span not in source_text:
            raise StateError('INVALID_SOURCE', '偏好操作必须来自当前用户原话', 422)
        if str(data.preference_id) not in data.source_span and data.preference_id not in selected_preference_ids:
            raise StateError('PREFERENCE_CONFIRMATION_REQUIRED', '请确认要修改的准确偏好', 422)
        patterns = {'delete': r'删除|忘记|delete|forget', 'revoke': r'撤销|忘记|revoke|forget',
            'pause': r'暂停|pause', 'resume': r'恢复|resume'}
        if not re.search(patterns[data.control.action], data.source_span, re.I) or re.search(
                r'不要|不必|不用|别|do not|don.t', data.source_span, re.I):
            raise StateError('EXPLICIT_MEMORY_REQUIRED', '请明确确认偏好操作', 422)
        async def commit():
            return result(ctx, 'preference_control', await identity_service.control_preference(
                ctx.user_id, data.preference_id, data.control, context=ctx))
        return PreparedAction(result(ctx, 'preference_control', {'state': 'prepared'}), commit)

    return [ToolDefinition('preferences_read', '读取本人当前长期偏好、范围和修订', ReadPreferences,
                schema, read, permissions=frozenset({'preference:read'})),
        ToolDefinition('preference_remember', '用户明确要求长期记住后保存独立偏好；临时要求不保存',
            PreferenceWrite, schema, remember, permissions=frozenset({'preference:write'}), side_effect=True, timeout_seconds=45),
        ToolDefinition('preference_control', '按用户明确选择暂停、恢复、撤销或删除准确偏好',
            ChangePreference, schema, change, permissions=frozenset({'preference:write'}), side_effect=True)]
