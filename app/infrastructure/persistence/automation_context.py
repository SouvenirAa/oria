"""One PG proof for the save-only historical target exception, shared by M5/M6."""
import sqlalchemy as sa

from app.domain.agent_contracts import AutomationAgentRequest
from app.domain.state_contracts import StateError
from app.infrastructure.db import schema
from app.infrastructure.persistence.run_state import one, owned


UNSET=object()


async def validate_save_only_context_on(c,user_id,run,operation,*,request=None,
        expected_requirement_revision_id=None,expected_build_version_id=UNSET,
        read_owned=None,read_one=None):
    if operation.get('actor_type')!='automation' or operation.get('effect_policy')!='save_only':
        return None
    read_owned,read_one=read_owned or owned,read_one or one
    t=schema.metadata.tables
    request=request or AutomationAgentRequest.model_validate(operation['input_payload']['agent_request'])
    occurrence=await read_owned(c,t['automation_occurrences'],request.source_occurrence_id,user_id)
    definition=await read_owned(c,t['automation_definitions'],occurrence['definition_id'],user_id)
    revision=await read_owned(c,t['automation_revisions'],occurrence['revision_id'],user_id)
    evidence=await read_one(c,sa.select(t['governance_audit_events']).where(
        t['governance_audit_events'].c.id==occurrence['consent_event_id']))
    target=(occurrence['input_manifest'] or {}).get('target') or {}
    accepted=(operation['input_payload'] or {}).get('target') or {}
    requirement=await read_owned(c,t['requirement_revisions'],run['requirement_revision_id'],user_id)
    if (occurrence['operation_id']!=operation['id'] or occurrence['run_id']!=run['id']
        or occurrence['state'] not in {'queued','running'}
        or operation.get('actor_ref')!=definition['id']
        or definition['current_revision_id']!=revision['id'] or definition['control_epoch']!=occurrence['accepted_control_epoch']
        or (definition['state']!='enabled' and not (definition['state']=='paused' and occurrence['trigger_kind']=='manual'))
        or revision['consent_event_id']!=request.consent_event_id or occurrence['consent_event_id']!=request.consent_event_id
        or not evidence or evidence['owner_user_id']!=user_id or evidence['subject_id']!=revision['id']
        or evidence['action']!='automation.authorization.approve' or evidence['outcome']!='applied'
        or evidence['snapshot_sha256']!=revision['input_sha256']
        or definition['conversation_id']!=run['conversation_id'] or definition['task_id']!=run.get('task_id')
        or target!=accepted or target.get('requirement_revision_id')!=str(run['requirement_revision_id'])
        or target.get('requirement_input_hash')!=requirement['input_hash']
        or target.get('conversation_id')!=str(run['conversation_id']) or target.get('task_id')!=str(run.get('task_id'))
        or str(target.get('base_build_version_id'))!=str(operation.get('base_build_version_id'))
        or run['deadline_at']>occurrence['deadline_at']):
        raise StateError('AUTOMATION_CONTEXT_INVALID','自动执行的来源、批准或当前版本不匹配',403)
    if expected_requirement_revision_id is not None and str(expected_requirement_revision_id)!=target['requirement_revision_id']:
        raise StateError('AUTOMATION_CONTEXT_INVALID','本次处理未使用批准的准确需求修订',403)
    if expected_build_version_id is not UNSET and str(expected_build_version_id)!=str(target.get('base_build_version_id')):
        raise StateError('AUTOMATION_CONTEXT_INVALID','本次处理未使用批准的准确配置基线',403)
    if target.get('base_build_version_id'):
        from uuid import UUID
        version=await read_owned(c,t['build_versions'],UUID(target['base_build_version_id']),user_id)
        build=await read_owned(c,t['builds'],version['build_id'],user_id)
        if (target.get('target_mode')=='fixed_version' and version['requirement_revision_id']!=run['requirement_revision_id']) or build['requirement_id']!=requirement['requirement_id'] or build['conversation_id']!=run['conversation_id']:
            raise StateError('AUTOMATION_CONTEXT_INVALID','历史配置基线不属于批准需求',403)
    return {'instructions':revision['instructions'],'target':target,'request':request,
        'occurrence_id':occurrence['id'],'definition_id':definition['id']}
