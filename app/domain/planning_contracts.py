"""Bounded, non-executable plan and read-only expert output contracts."""
from typing import Literal
from pydantic import Field, model_validator
from app.domain.state_contracts import Input


class PlanStep(Input):
    step_key: str = Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')
    title: str = Field(min_length=1,max_length=120)
    description: str = Field(default='',max_length=2000)
    execution_kind: Literal['direct','tool','expert']
    goal_refs: list[str] = Field(min_length=1,max_length=24)
    required: bool = True
    depends_on: list[str] = Field(default_factory=list,max_length=12)
    expected_artifact_kind: str = Field(min_length=1,max_length=80)
    profile_key: Literal['evidence_research','candidate_analysis'] | None = None

    @model_validator(mode='after')
    def kind(self):
        if (self.execution_kind=='expert')!=(self.profile_key is not None):
            raise ValueError('Expert steps require an approved profile')
        return self


def validate_steps(steps,required_goal_refs):
    parsed=[s if isinstance(s,PlanStep) else PlanStep.model_validate(s) for s in steps]
    if not 1<=len(parsed)<=12:raise ValueError('Plan requires one to twelve steps')
    by_key={s.step_key:s for s in parsed}
    if len(by_key)!=len(parsed):raise ValueError('Duplicate plan step key')
    visiting=set();visited=set()
    def visit(key):
        if key in visiting:raise ValueError('Cyclic plan dependencies')
        if key in visited:return
        if key not in by_key:raise ValueError('Unknown prerequisite step')
        visiting.add(key)
        for dep in by_key[key].depends_on:visit(dep)
        visiting.remove(key);visited.add(key)
    for key in by_key:visit(key)
    covered={g for s in parsed if s.required for g in s.goal_refs}
    if not set(required_goal_refs)<=covered:raise ValueError('Required goal coverage cannot be removed')
    return [s.model_dump(mode='json') for s in parsed]


class ExpertClaim(Input):
    text: str = Field(min_length=1,max_length=2000)
    evidence_refs: list[str] = Field(default_factory=list,max_length=32)
    qualification: Literal['supported','evidence_only','unresolved'] = 'evidence_only'


class ExpertResult(Input):
    status: Literal['completed','partial','blocked']
    summary: str = Field(min_length=1,max_length=6000)
    claims: list[ExpertClaim] = Field(default_factory=list,max_length=64)
    evidence_refs: list[str] = Field(default_factory=list,max_length=128)
    conditions: list[str] = Field(default_factory=list,max_length=64)
    unresolved: list[str] = Field(default_factory=list,max_length=64)
    input_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


EXPERT_TOOL_ALLOWLISTS = {
    'evidence_research':frozenset({'knowledge_search','evidence_read','product_read'}),
    'candidate_analysis':frozenset({'catalog_search','product_read','price_read','benchmark_read','build_read','build_compare','check_explain'}),
}


def expert_tools(profile_key,definitions,parent_permissions,phase):
    allow=EXPERT_TOOL_ALLOWLISTS[profile_key]
    return [tool for tool in definitions if tool.name in allow and not tool.side_effect
            and tool.permissions<=parent_permissions and phase in tool.allowed_phases]
