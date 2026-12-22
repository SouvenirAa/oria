"""Short fenced M6 transactions for explicit preference and clarification writes."""
from uuid import uuid4

import sqlalchemy as sa

from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.run_state import (RunStateStore, append_event, db_now,
    fenced, one, tables)
from app.infrastructure.persistence.user_state import owned, source_message


class PostgresAgentActions:
    def __init__(self,engine):
        self.engine=engine;self.runs=RunStateStore(engine)

    async def preference(self,ctx,data):
        if data.state=='revoked':
            if data.value is not None:raise StateError('INVALID_ARGUMENT','撤销偏好不附带新值',422)
        elif data.key in {'preferred_brands','excluded_brands'}:
            if not isinstance(data.value,list) or not all(isinstance(v,str) and len(v)<=256 for v in data.value):
                raise StateError('INVALID_ARGUMENT','品牌偏好必须为名称列表',422)
        elif not isinstance(data.value,str) or len(data.value)>256:
            raise StateError('INVALID_ARGUMENT','偏好应为短文本',422)
        if data.state=='active' and data.key=='noise_preference' and data.value not in {'quiet','balanced','performance'}:
            raise StateError('INVALID_ARGUMENT','噪声偏好不符合合同',422)
        async with self.engine.begin() as c:
            run,_=await fenced(c,ctx.run_id,ctx.worker_id,ctx.fencing_token,ctx.user_id)
            req=await owned(c,'requirements',ctx.user_id,ctx.requirement_id,lock=True)
            if req['current_revision_id']!=ctx.requirement_revision_id:raise StateError('VERSION_CONFLICT','需求已变化')
            await source_message(c,ctx.user_id,ctx.source_message_id,ctx.conversation_id)
            message=await owned(c,'messages',ctx.user_id,ctx.source_message_id)
            if data.source_span not in message['body']['text']:
                raise StateError('SOURCE_SPAN_MISMATCH','偏好来源不符',422)
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),
                            {'key':canonical_hash([str(ctx.user_id),data.key])})
            t=tables()['user_preferences']
            old=await one(c,sa.select(t).where(t.c.user_id==ctx.user_id,t.c.preference_key==data.key).with_for_update())
            if (old['version_number'] if old else 0)!=data.expected_version:
                raise StateError('VERSION_CONFLICT','偏好版本已变化')
            if data.state=='revoked' and old is None:raise StateError('NOT_FOUND','该偏好不存在',404)
            values={'value':{'value':data.value},'version_number':data.expected_version+1,
                'source_message_id':ctx.source_message_id,'state':data.state,'updated_at':sa.func.clock_timestamp(),
                'schema_version':'preference-v1'}
            statement=t.update().where(t.c.id==old['id']).values(**values) if old else t.insert().values(
                id=uuid4(),user_id=ctx.user_id,preference_key=data.key,**values)
            row=await one(c,statement.returning(t))
            await append_event(c,run,'preference.updated',{'key':data.key,'version':row['version_number']})
            return row

    async def clarify(self,ctx,field,question):
        from app.domain.state_contracts import RequirementDraft
        schema=RequirementDraft.model_json_schema()
        answer=schema['properties'][field]
        # Resolve local Pydantic refs to a self-contained answer schema. M2 rejects
        # unresolved refs, and never fetches schemas from external locations.
        def expand(value):
            if isinstance(value,list):return [expand(v) for v in value]
            if not isinstance(value,dict):return value
            if '$ref' in value:
                key=value['$ref'].split('/')[-1]
                return expand(schema['$defs'][key])
            return {k:expand(v) for k,v in value.items() if k not in {'$defs','default'}}
        question_schema={'field':field,'control':'text','label':question,
            'answer_schema':{'type':'object','properties':{'value':expand(answer)},
                'required':['value'],'additionalProperties':False}}
        # wait_for_user owns its fence and short commit. The current requirement
        # is checked by the Harness before dispatch and the M2 answer CAS later.
        return await self.runs.wait_for_user(ctx.user_id,ctx.run_id,ctx.worker_id,ctx.fencing_token,
            'agent-'+field,question,question_schema)
