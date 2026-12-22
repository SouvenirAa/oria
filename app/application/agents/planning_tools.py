"""Explicit bounded plan/dispatch tools. Adoption remains a server use case."""
import json
from uuid import UUID
from pydantic import Field,model_validator
from app.domain.state_contracts import Input,StateError
from app.domain.planning_contracts import PlanStep,ExpertResult
from app.domain.agent_contracts import ToolDefinition,ToolResult,PreparedAction


class CreatePlan(Input):
    goal: str = Field(min_length=1,max_length=2000)
    steps: list[PlanStep] = Field(min_length=1,max_length=12)
    dispatch_request_key: str | None = Field(default=None,min_length=1,max_length=128,
        description='提供后，在创建计划的同一次调用中派发所有无前置依赖的只读专家步骤')


class ReadPlan(Input):
    plan_id: UUID


class UpdatePlan(ReadPlan):
    expected_version: int = Field(ge=1,strict=True)
    expected_revision_id: UUID
    steps: list[PlanStep] = Field(min_length=1,max_length=12)
    change_reason: str = Field(min_length=1,max_length=1000)


class DispatchExpert(Input):
    profile_key: str = Field(pattern=r'^(evidence_research|candidate_analysis)$')
    idempotency_key: str = Field(min_length=1,max_length=128)
    step_execution_id: UUID | None = None
    initial_goal: str | None = Field(default=None,min_length=1,max_length=2000)
    background: bool = False

    @model_validator(mode='after')
    def target(self):
        if (self.step_execution_id is None)==(self.initial_goal is None):
            raise ValueError('Provide an existing step or an initial expert goal')
        return self


class ReadExpert(Input):
    dispatch_id: UUID


class BindPlanResult(Input):
    step_execution_id: UUID
    tool_call_id: str = Field(min_length=1,max_length=128)


def _object(properties,required=None):
    return {'type':'object','properties':properties,'required':required or list(properties),'additionalProperties':False}


STEP_SCHEMA=PlanStep.model_json_schema()
EXECUTION_SCHEMA=_object({'id':{'type':'string'},'step_key':{'type':'string'},'state':{'type':'string',
    'enum':['pending','running','result_ready','blocked','failed','cancelled','skipped']},
    'adoption_state':{'type':'string','enum':['not_applicable','pending','accepted','rejected','stale']}})
PLAN_SCHEMA=_object({'id':{'type':'string'},'revision_id':{'type':'string'},'lock_version':{'type':'integer','minimum':1},
    'state':{'type':'string','enum':['active','waiting_user','blocked','completed','failed','cancelled','superseded']},
    'goal':{'type':'string'},'steps':{'type':'array','items':STEP_SCHEMA,'maxItems':12},
    'executions':{'type':'array','items':EXECUTION_SCHEMA,'maxItems':12}})
DISPATCH_SCHEMA=_object({'id':{'type':'string'},'child_run_id':{'type':'string'},'step_execution_id':{'type':'string'},
    'input_sha256':{'type':'string','pattern':'^[0-9a-f]{64}$'},'deadline_at':{'type':'string'}})


def _schema(action,field,shape):
    result=_object({'action':{'const':action},field:{'anyOf':[shape,{'type':'null'}]}})
    result['$defs']=ExpertResult.model_json_schema().get('$defs',{})
    return result


DISPATCH_RESULT_SCHEMA=_schema('expert_dispatch','dispatch',DISPATCH_SCHEMA)
DISPATCH_RESULT_SCHEMA['properties'].update({
    'plan':{'anyOf':[PLAN_SCHEMA,{'type':'null'}]},
    'report_available':{'type':'boolean'},
    'background':{'type':'boolean'},
})
CREATE_RESULT_SCHEMA=_schema('plan_create','plan',PLAN_SCHEMA)
CREATE_RESULT_SCHEMA['properties']['dispatches']={'type':'array','items':DISPATCH_SCHEMA,'maxItems':3}


def _plan(data):
    p,v=data['plan'],data['revision']
    return {'id':str(p['id']),'revision_id':str(v['id']),'lock_version':p['lock_version'],
        'state':p['state'],'goal':v['goal'],'steps':v['steps'],
        'executions':[{k:str(x[k]) for k in ('id','step_key','state','adoption_state')} for x in data['executions']]}


def _dispatch(row):
    return {'id':str(row['id']),'child_run_id':str(row['child_run_id']),
        'step_execution_id':str(row['plan_step_execution_id']),'input_sha256':row['input_sha256'],
        'deadline_at':row['deadline_at'].isoformat()}


def _result(ctx,data):
    return ToolResult(status='ok',data=json.loads(json.dumps(data,default=str)),
                      requirement_revision_id=ctx.requirement_revision_id)


def planning_tools(plans,*,authorization_id=None,state=None):
    async def create(ctx,args):
        if args.dispatch_request_key is not None and 'expert:dispatch' not in ctx.permissions:
            raise StateError('PERMISSION_DENIED','缺少派发只读专家的权限',403)
        pending=_result(ctx,{'action':'plan_create','plan':None})
        async def commit():
            steps=[step.model_dump(mode='json') for step in args.steps]
            if args.dispatch_request_key is None:
                return _result(ctx,{'action':'plan_create','plan':_plan(await plans.create(ctx,args.goal,steps))})
            plan,dispatches=await plans.create_and_dispatch(ctx,args.goal,steps,args.dispatch_request_key,
                authorization_id=authorization_id)
            return _result(ctx,{'action':'plan_create','plan':_plan(plan),'dispatches':[_dispatch(row) for row in dispatches]})
        return PreparedAction(pending,commit)
    async def update(ctx,args):
        pending=_result(ctx,{'action':'plan_update','plan':None})
        async def commit():return _result(ctx,{'action':'plan_update','plan':_plan(await plans.revise(ctx,args.plan_id,args.expected_version,args.expected_revision_id,
            [s.model_dump(mode='json') for s in args.steps],change_reason=args.change_reason))})
        return PreparedAction(pending,commit)
    async def read(ctx,args):return _result(ctx,{'action':'plan_read','plan':_plan(await plans.read(ctx,args.plan_id))})
    async def bind(ctx,args):
        pending=_result(ctx,{'action':'plan_bind_result','plan':None})
        async def commit():
            row=await plans.bind_tool_call(ctx,args.step_execution_id,args.tool_call_id)
            return _result(ctx,{'action':'plan_bind_result','plan':_plan(await plans.read(ctx,row['plan_id']))})
        return PreparedAction(pending,commit)
    async def dispatch(ctx,args):
        if args.initial_goal is not None and 'plan:write' not in ctx.permissions:
            raise StateError('PERMISSION_DENIED','缺少创建计划的权限',403)
        pending=_result(ctx,{'action':'expert_dispatch','dispatch':None})
        async def commit():
            step_id=args.step_execution_id
            data={'action':'expert_dispatch'}
            if args.initial_goal is not None:
                step=PlanStep(step_key='expert_review',title='只读专家核对',description=args.initial_goal,
                    execution_kind='expert',goal_refs=list(plans.required_goal_refs) or ['expert_review'],
                    expected_artifact_kind='evidence_report',profile_key=args.profile_key)
                plan=await plans.create(ctx,args.initial_goal,[step.model_dump(mode='json')])
                data['plan']=_plan(plan)
                if state is not None:state.data['active_plan']=data['plan']
                step_id=plan['executions'][0]['id']
            options={'background':True} if args.background else {}
            row=await plans.dispatch(ctx,step_id,args.profile_key,{},args.idempotency_key,
                authorization_id=authorization_id,**options)
            data['dispatch']=_dispatch(row)
            if row.get('input_manifest',{}).get('background') is True:
                data.update(background=True,report_available=False)
            return _result(ctx,data)
        return PreparedAction(pending,commit)
    async def result_read(ctx,args):
        from app.infrastructure.persistence.run_state import owned
        async with plans.engine.connect() as c:
            row=await owned(c,plans.t['expert_dispatches'],args.dispatch_id,ctx.user_id)
            if row['coordinator_run_id']!=ctx.run_id:raise StateError('NOT_FOUND','专家结果不存在',404)
            step=await owned(c,plans.t['plan_step_executions'],row['plan_step_execution_id'],ctx.user_id)
            return _result(ctx,{'action':'expert_result_read','result':{'dispatch':_dispatch(row),
                'execution':{k:str(step[k]) for k in ('id','step_key','state','adoption_state')},
                'output':step['result_manifest'] if step['state']=='result_ready' and step['adoption_state']=='accepted' else None}})
    phases=frozenset({'understanding','retrieval','solving','checking'})
    return [
        ToolDefinition('plan_create','为当前任务建立最多12步的动态计划；dispatch_request_key 可同时派发无前置依赖的只读专家；不能修改预算或业务事实',CreatePlan,CREATE_RESULT_SCHEMA,create,frozenset({'plan:write'}),phases,True),
        ToolDefinition('plan_update','追加计划修订并保留必要目标和已执行历史',UpdatePlan,_schema('plan_update','plan',PLAN_SCHEMA),update,frozenset({'plan:write'}),phases,True),
        ToolDefinition('plan_read','读取当前准确计划、执行和采用状态',ReadPlan,_schema('plan_read','plan',PLAN_SCHEMA),read,frozenset({'plan:read'}),phases),
        ToolDefinition('plan_bind_result','申请将准确成功工具调用绑定当前工具步骤；服务端验证evidence_report/product_candidates/prices/benchmark/configuration/version_compare，不能自行标完成',BindPlanResult,
            _schema('plan_bind_result','plan',PLAN_SCHEMA),bind,frozenset({'plan:write'}),phases,True),
        ToolDefinition('expert_dispatch','按已有步骤或 initial_goal 派发只读专家；有独立工作可用 background=true，派发后继续独立工作，报告采纳后见 expert_reports',DispatchExpert,DISPATCH_RESULT_SCHEMA,dispatch,frozenset({'expert:dispatch'}),phases,True),
        ToolDefinition('expert_result_read','按需回查已采纳的完整专家报告；已有当前 expert_reports 时无需再次读取',ReadExpert,
            _schema('expert_result_read','result',_object({'dispatch':DISPATCH_SCHEMA,'execution':EXECUTION_SCHEMA,
                'output':{'anyOf':[ExpertResult.model_json_schema(),{'type':'null'}]}})),result_read,frozenset({'plan:read'}),phases),
    ]
