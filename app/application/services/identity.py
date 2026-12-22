"""User-controlled preference facts and conversation metadata operations."""
from __future__ import annotations
import re

from app.config import Settings
from app.domain.identity_contracts import (PreferenceFact, PreferenceWrite, applicable_preference,
    evaluate_preference, fallback_title, validate_title)
from app.domain.state_contracts import StateError


def checked_conflicts(reply, existing):
    if not isinstance(reply, dict) or set(reply) != {'conflicts'} or not isinstance(reply['conflicts'], list):
        raise StateError('MODEL_OUTPUT_INVALID', '偏好冲突核查格式不正确', 422)
    allowed = {(str(f['id']), str(f['revision_id'])): f for f in existing}
    result = []
    for item in reply['conflicts']:
        if not isinstance(item, dict) or set(item) != {'preference_id', 'revision_id'}:
            raise StateError('MODEL_OUTPUT_INVALID', '冲突必须引用现行偏好修订', 422)
        fact = allowed.get((str(item['preference_id']), str(item['revision_id'])))
        if fact is None:
            raise StateError('MODEL_OUTPUT_INVALID', '冲突引用超出当前用户的现行偏好', 422)
        result.append({'preference_id': fact['id'], 'revision_id': fact['revision_id'], 'statement': fact['statement']})
    return result


class IdentityService:
    def __init__(self, repository, model_operations=None, semantic_index=None, *, settings: Settings | None = None):
        self.repository = repository
        self.model_operations = model_operations
        self.semantic_index = semantic_index
        self.settings = settings or Settings()

    async def _model_complete(self, user_id, operation_id, purpose, payload):
        try:
            return await self.model_operations.complete(user_id, operation_id, purpose, payload)
        except (StateError, OSError, TimeoutError) as exc:
            await self.repository.finish_operation(user_id, operation_id,
                {'state': 'failed', 'reason': '当前提炼服务不可用，原有偏好保持不变'})
            raise StateError('MODEL_OPERATION_FAILED', '当前提炼服务不可用，原有偏好保持不变', 503) from exc

    async def first_send(self, user_id, request, idempotency_key):
        # The committed first message and deterministic short title do not depend on a model.
        return await self.repository.first_send(user_id, request, idempotency_key)

    async def generate_title(self, user_id, conversation_id, source_message_id, suggested_title=None, *, allow_model=True):
        identity = await self.repository.prepare_title(user_id, conversation_id, source_message_id)
        if identity is None:
            return {'state': 'unchanged'}
        succeeded = True
        try:
            if re.fullmatch(r'\s*(你好|您好|嗨|在吗|早上好|hello|hi|こんにちは)[！!。，,.?？\s]*',identity['text'],re.I):
                succeeded, title = False, fallback_title(identity['text'])
            elif suggested_title is not None:
                title = validate_title(suggested_title)
            elif allow_model and self.model_operations is not None:
                reply = await self.model_operations.complete(user_id, identity['operation_id'], 'conversation_title', {
                    'text': identity['text'], 'rules': {'maximum_characters': 40,
                    'target_characters': [8, 20], 'no_invented_facts': True, 'plain_text': True}})
                if set(reply) != {'title'}:
                    raise StateError('MODEL_OUTPUT_INVALID', '标题响应格式不正确', 422)
                title = validate_title(reply['title'])
            else:
                succeeded, title = False, fallback_title(identity['text'])
        except (StateError, ValueError, TypeError, KeyError, OSError, TimeoutError):
            succeeded, title = False, fallback_title(identity['text'])
        result = await self.repository.complete_title(user_id, identity, title, model_succeeded=succeeded)
        return {'state': 'updated' if result else 'superseded', 'conversation': result}

    async def rename_title(self, user_id, conversation_id, request):
        return await self.repository.rename_title(user_id, conversation_id, request)

    async def list_preferences(self, user_id, **filters):
        return await self.repository.list_preferences(user_id, **filters)

    async def save_preference(self, user_id, request, idempotency_key=None, *, context=None):
        request = PreferenceWrite.model_validate(request)
        accepted = await self.repository.prepare_operation(user_id, 'preference.extract',
            request.model_dump(mode='json'), request.source_message_id, idempotency_key,context=context)
        operation_id = accepted['operation_id']
        if accepted['replay'] is not None:
            return accepted['replay']
        if accepted['pending']:
            return {'state': 'processing', 'operation_id': operation_id}
        if request.fact is not None or request.facts is not None:
            facts = request.facts or [request.fact]
        else:
            if self.model_operations is None:
                response = {'state': 'confirmation_required', 'operation_id': operation_id,
                    'reason': '请确认偏好范围、喜欢或避免，以及是否必须满足'}
                await self.repository.finish_operation(user_id, operation_id, response)
                return response
            response = await self._model_complete(user_id, operation_id, 'preference_extract', {
                'source_text': request.source_text, 'domain_hint': request.domain_hint,
                'rules': {'continuous_original_span': True, 'preserve_negation_and_strength': True,
                    'no_silent_scope_guess': True, 'split_independent_scopes': True,
                    'return_facts_array_or_clarification': True, 'maximum_facts': 16,
                    'storage_media': 'Use target_categories ["Storage"] and type SSD/HDD/SSHD. '
                    'For a capacity floor on each SSD, set applicability.storage_type to SSD and use a capacity_gb condition. '
                    'For "only choose brand X SSD" or "avoid brand X SSD", keep both storage_type=SSD and '
                    'manufacturer_id as conditions in the same like or avoid fact, respectively.'},
                'response_schema': PreferenceFact.model_json_schema()})
            if isinstance(response, dict) and set(response) == {'clarification'} and isinstance(response['clarification'], str):
                result = {'state': 'confirmation_required', 'operation_id': operation_id, 'reason': response['clarification']}
                await self.repository.finish_operation(user_id, operation_id, result)
                return result
            try:
                if isinstance(response, dict) and set(response) == {'facts'}:
                    if not isinstance(response['facts'], list) or not 1 <= len(response['facts']) <= 16:
                        raise ValueError('Invalid fact count')
                    facts = [PreferenceFact.model_validate(f) for f in response['facts']]
                else:
                    facts = [PreferenceFact.model_validate(response)]
            except (ValueError, TypeError) as exc:
                await self.repository.finish_operation(user_id, operation_id,
                    {'state': 'failed', 'reason': '偏好提炼未通过格式校验，原有偏好保持不变'})
                raise StateError('MODEL_OUTPUT_INVALID', '偏好提炼未通过格式校验', 422) from exc
            if any(f.exception_of_preference_id for f in facts):
                result = {'state': 'confirmation_required', 'operation_id': operation_id,
                    'reason': '请确认是否将这条偏好保存为原偏好的长期范围例外'}
                await self.repository.finish_operation(user_id, operation_id, result)
                return result
        if request.replace_preference_id and len(facts) != 1:
            raise StateError('INVALID_ARGUMENT', '一次替换只对应一条准确偏好', 422)
        existing = await self.repository.preference_conflict_facts(user_id)
        for fact in facts:
            if fact.source_text not in request.source_text:
                await self.repository.finish_operation(user_id, operation_id,
                    {'state': 'failed', 'reason': '提炼内容与连续原话不一致'})
                raise StateError('INVALID_SOURCE', '提炼偏好必须保留连续原话', 422)
            relevant = [f for f in existing['preferences'] if str(f['id']) != str(request.replace_preference_id)
                and not (f['scope_kind'] == fact.scope_kind == 'domain' and f['domain_key'] != fact.domain_key)
                and not (f.get('target_categories') and fact.target_categories and
                         not set(f['target_categories']) & set(fact.target_categories))]
            if relevant and (not fact.normalized_conditions or any(not f.get('normalized_conditions') for f in relevant)):
                if self.model_operations is None:
                    conflicts = None
                else:
                    verdict = await self._model_complete(user_id, operation_id, 'preference_conflict', {
                        'candidate': fact.model_dump(mode='json'), 'existing': relevant,
                        'rules': {'require_overlapping_scope': True, 'soft_specific_override_is_not_conflict': True,
                            'cannot_override_required_implicitly': True, 'only_exact_current_revision_references': True}})
                    conflicts = checked_conflicts(verdict, relevant)
                if conflicts is None or conflicts:
                    result = {'state': 'confirmation_required' if conflicts is None else 'conflict',
                        'operation_id': operation_id, 'proposal': fact.model_dump(mode='json'),
                        'conflicts': conflicts or [], 'reason': '请确认这条表达与已有偏好的适用范围和取舍'}
                    await self.repository.finish_operation(user_id, operation_id, result)
                    return result
        if len(facts) == 1:
            return await self.repository.save_preference(user_id, request, facts[0], operation_id, context=context)
        return await self.repository.save_preferences(user_id, request, facts, operation_id, context=context)

    async def control_preference(self, user_id, preference_id, request, idempotency_key=None, *, context=None):
        return await self.repository.control_preference(user_id, preference_id, request,
            idempotency_key=idempotency_key, context=context)

    async def snapshot_preferences(self, user_id, *, domain_key, category=None, recipient='self',
            usage=None, query=None, soft_limit=20, exceptions=()):
        snapshot = await self.repository.snapshot_preferences(user_id, domain_key=domain_key,
            category=category, recipient=recipient, usage=usage, exceptions=exceptions)
        # Required facts and compilable soft facts are complete. Indexes only select free-text soft facts.
        structured = [f for f in snapshot['soft'] if f.get('normalized_conditions')]
        free = [f for f in snapshot['soft'] if not f.get('normalized_conditions')]
        if type(soft_limit) is not int or not 1 <= soft_limit <= 200:
            raise StateError('INVALID_ARGUMENT', '无效的偏好上下文预算', 422)
        snapshot['soft'] = structured + free[:soft_limit]
        snapshot['omitted_free_text_count'] = max(0, len(free) - soft_limit)
        if self.semantic_index is not None and query and len(free) > soft_limit:
            try:
                candidates = await self.semantic_index.search(user_id=user_id, query=query,
                    domain_key=domain_key, category=category,recipient=recipient,usage=usage,limit=soft_limit)
                # Revalidate user, active revision, scope and profile against PG's already frozen set.
                allowed = {(str(f['id']), str(f['revision_id'])): f for f in free}
                chosen = []
                for item in candidates:
                    if str(item.get('user_id')) != str(user_id):
                        continue
                    fact = allowed.get((str(item.get('preference_id')), str(item.get('revision_id'))))
                    if fact and fact not in chosen:
                        chosen.append(fact)
                        if len(chosen) == soft_limit:
                            break
                snapshot['soft'] = structured + chosen
                snapshot['index_status'] = 'private_index_postgres_revalidated'
                snapshot['omitted_free_text_count'] = len(free) - len(chosen)
            except (OSError, TimeoutError, StateError, TypeError, ValueError):
                snapshot['index_status'] = 'postgres_fallback'
        return snapshot

    async def assert_profile_version(self, user_id, expected, connection=None):
        return await self.repository.assert_profile_version(user_id, expected, connection=connection)

    async def validate_task_exceptions(self, user_id, task_id, source_message_id, exceptions):
        return await self.repository.validate_task_exceptions(user_id, task_id, source_message_id, exceptions)

    async def continue_run(self, user_id, conversation_id, request, idempotency_key):
        return await self.repository.continue_run(user_id, conversation_id, request, idempotency_key,
            deadline_seconds=self.settings.agent_execution_timeout_seconds)
