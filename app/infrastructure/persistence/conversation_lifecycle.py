"""Conversation-scoped content erasure; accounting identities remain immutable."""
from pathlib import Path
import shutil
import gzip
import json
from uuid import UUID
import sqlalchemy as sa
from app.infrastructure.db import schema as s
from app.domain.state_contracts import StateError

# The parent edge is explicit: never follow shared catalog, preference or method IDs.
EDGES = {
'requirement_revisions': ('requirements','requirement_id'), 'build_versions':('builds','build_id'),
'build_items':('build_versions','build_version_id'), 'build_evaluations':('build_versions','build_version_id'),
'build_item_components':('build_items','parent_item_id'), 'evaluation_evidence':('build_evaluations','evaluation_id'),
'idempotency_records':('operations','operation_id'), 'run_attempts':('runs','run_id'),
'run_events':('runs','run_id'), 'run_snapshots':('runs','run_id'), 'tool_executions':('runs','run_id'),
'clarifications':('runs','run_id'), 'run_skill_bindings':('runs','run_id'),
'execution_plan_revisions':('execution_plans','plan_id'), 'plan_step_executions':('execution_plans','plan_id'),
'expert_dispatches':('runs','coordinator_run_id'), 'model_call_reservations':('operations','operation_id'),
'dependency_call_permits':('runs','run_id'), 'automation_revisions':('automation_definitions','definition_id'),
'automation_occurrences':('automation_definitions','definition_id'), 'automation_reports':('automation_definitions','definition_id'),
'notifications':('automation_definitions','definition_id'), 'saved_results':('recommendation_results','result_id')}
# Only content columns can change through the privacy exception. IDs, ownership,
# timestamps, token/cost amounts and settlement identities never enter this list.
CONTENT = {
'messages':dict(body={},redacted_at='NOW'),
'conversations':dict(title='已删除会话'),
'requirements':dict(state='archived'),
'requirement_revisions':dict(payload={},field_provenance={},budget_minor=None),
'builds':dict(title='已删除方案',state='archived'),
'build_versions':dict(result_summary={},data_versions={},new_purchase_total_minor=None,reference_total_minor=None,current_purchase_total_minor=None),
'build_items':dict(fact_snapshot={}), 'build_evaluations':dict(result={}),
'evaluation_evidence':dict(), 'build_item_components':dict(),
'idempotency_records':dict(response_body={}),
'operations':dict(input_payload={},result_ref=None),
'runs':dict(checkpoint={},result_payload={},error={},resume_checkpoint_ref=None),
'run_attempts':dict(error=None),
'run_events':dict(payload={}), 'run_snapshots':dict(snapshot={}),
'tool_executions':dict(input_projection={},output_projection=None,assertion_results={},output_ref=None,error=None),
'clarifications':dict(reason='已删除',question_schema={},answer={}),
'conversation_tasks':dict(title='已删除任务',state='archived'),
'routing_decisions':dict(proposal={},uncertainties={}),
'message_task_links':dict(source_span={}), 'task_dependencies':dict(dependency_payload={}),
'budget_allocations':dict(explanation='',limit_minor=0,min_required_minor=0),
'budget_group_revisions':dict(cost_scope={},total_limit_minor=0,unallocated_minor=0),
'selection_versions':dict(data_versions={},selected_candidate_id=None),
'group_result_versions':dict(known_purchase_total_minor=0,purchase_total_minor=None),
'selection_candidates':dict(fact_snapshot={},evidence_refs={}),
'recommendation_results':dict(title='已删除方案',purchase_total_minor=None),
'execution_plan_revisions':dict(goal='已删除',change_reason='已删除',steps=[{'step_key':'erased','goal':'已删除'}],coverage_manifest={}),
'plan_step_executions':dict(result_manifest={},validation_results={}),
'expert_dispatches':dict(input_manifest={}),
'run_skill_bindings':dict(metadata={}),
'model_call_reservations':dict(context_payload={}),
'automation_definitions':dict(name='已删除会话提醒',state='deleted',next_scheduled_for_at=None,deleted_at='NOW'),
'automation_revisions':dict(instructions='已删除',target_refs={},notification_policy={},price_rule={},permission_binding={},payload={}),
'automation_occurrences':dict(input_manifest={},error_detail=None),
'automation_reports':dict(public_summary='已删除',result_payload={},evidence_manifest={}),
'notifications':dict(payload={},state='suppressed',suppressed_reason='CONVERSATION_DELETED'),
'saved_results':dict(removed_at='NOW'),
'user_preference_revisions':dict(source_text='COPY_STATEMENT',parser_identity={}),
'skill_revisions':dict(source_refs=[])}

async def archive(engine,uid,cid,archived):
 async with engine.begin() as c:
  row=(await c.execute(sa.select(s.state_tables['conversations']).where(s.state_tables['conversations'].c.id==cid,s.state_tables['conversations'].c.user_id==uid).with_for_update())).mappings().first()
  if row is None or row['state']=='deleted':raise StateError('NOT_FOUND','会话不存在',404)
  await c.execute(s.state_tables['conversations'].update().where(s.state_tables['conversations'].c.id==cid).values(state='archived' if archived else 'active',updated_at=sa.func.clock_timestamp()))
 return {'id':str(cid),'state':'archived' if archived else 'active'}

async def erase(engine,uid,cid,confirm,*,archive_root=None):
 if confirm is not True:raise StateError('INVALID_ARGUMENT','删除需要明确确认',422)
 counts={}
 async with engine.begin() as c:
  conv=s.state_tables['conversations'];row=(await c.execute(sa.select(conv).where(conv.c.id==cid,conv.c.user_id==uid).with_for_update())).mappings().first()
  if row is None:raise StateError('NOT_FOUND','会话不存在',404)
  run=s.state_tables['runs'];runids=list((await c.execute(sa.select(run.c.id).where(run.c.conversation_id==cid))).scalars())
  inv=s.metadata.tables['model_invocations'];invocation_ids=set(str(x) for x in (await c.execute(sa.select(inv.c.id).where(sa.or_(inv.c.conversation_id==cid,inv.c.run_id.in_(runids))))).scalars())
  if row['state']!='deleted':
   # Serializes against the same conversation guard used by normal writers.
   await c.execute(conv.update().where(conv.c.id==cid).values(state='deleted',chat_model_id=None,updated_at=sa.func.clock_timestamp()))
   await c.execute(sa.text("SELECT set_config('oria.erasure_conversation',:cid,true),set_config('oria.erasure_owner',:uid,true)"),{'cid':str(cid),'uid':str(uid)})
   for name,values in CONTENT.items():
    table=s.metadata.tables[name]
    actual={k:(sa.func.clock_timestamp() if v=='NOW' else table.c.statement if v=='COPY_STATEMENT' else v) for k,v in values.items() if k in table.c}
    if not actual:continue
    # Avoid assuming a JSON shape when a historical column is not JSON.
    updated=await c.execute(table.update().where(sa.func.oria_private_conversation(name,sa.func.to_jsonb(table.table_valued()))==cid).values(**actual))
    counts[name]=updated.rowcount
   aggregate_ids=[cid,*runids]
   for name in ('operations','conversation_tasks','recommendation_results'):
    table=s.metadata.tables[name]
    aggregate_ids.extend((await c.execute(sa.select(table.c.id).where(sa.func.oria_private_conversation(name,sa.func.to_jsonb(table.table_valued()))==cid))).scalars())
   outbox=s.state_tables['outbox_events']
   await c.execute(outbox.update().where(outbox.c.aggregate_id.in_(aggregate_ids)).values(payload={},last_error=None,state='dead',lease_owner=None,lease_expires_at=None))
   for name in ('evaluation_evidence','build_item_components','build_evaluations','build_items','selection_candidates'):
    table=s.metadata.tables[name]
    deleted=await c.execute(table.delete().where(sa.func.oria_private_conversation(name,sa.func.to_jsonb(table.table_valued()))==cid))
    counts[name]=deleted.rowcount
   await c.execute(run.update().where(run.c.conversation_id==cid,run.c.state.not_in(['succeeded','failed','cancelled'])).values(state='cancelled',cancel_requested_at=sa.func.clock_timestamp(),finished_at=sa.func.clock_timestamp(),lease_owner=None,lease_expires_at=None,scheduler_state='none',slot_expires_at=None,fencing_token=run.c.fencing_token+1))
  # Rows are FK identity tombstones. Private content is erased, not just hidden.
 # Exact server-generated owner/run directories only; never trust stored content paths.
 root=Path(archive_root or Path(__file__).resolve().parents[3]/'data/agent-runtime').resolve()
 owner_root=root/str(UUID(str(uid)))
 if owner_root.is_symlink():raise StateError('ERASURE_PATH_INVALID','私有文件路径异常',503)
 for rid in runids:
  folder=owner_root/str(UUID(str(rid)))
  if folder.is_symlink():folder.unlink()
  elif folder.exists():
   if not folder.resolve().is_relative_to(root):raise StateError('ERASURE_PATH_INVALID','私有文件路径异常',503)
   shutil.rmtree(folder)
 cache_base=(Path(__file__).resolve().parents[3]/'data/cache/model-api').resolve()
 cache_owner=cache_base/str(UUID(str(uid)))
 if cache_owner.is_symlink():raise StateError('ERASURE_PATH_INVALID','私有缓存路径异常',503)
 cache_root=cache_owner.resolve()
 if not cache_root.is_relative_to(cache_base):raise StateError('ERASURE_PATH_INVALID','私有缓存路径异常',503)
 if cache_root.is_dir():
  for cached in cache_root.glob('*.json.gz'):
   if cached.is_symlink() or not cached.resolve().is_relative_to(cache_root):continue
   record=json.loads(gzip.decompress(cached.read_bytes()))
   if record.get('invocation_id') in invocation_ids:cached.unlink()
 return {'id':str(cid),'state':'deleted','content_erased':True,'counts':counts,'retained':'minimal_tombstones_and_accounting'}
