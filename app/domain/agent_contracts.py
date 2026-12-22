"""M6 trusted execution context and strict tool envelopes, never model-owned."""
from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any, Awaitable, Callable, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.domain.state_contracts import Input

AGENT_POLICY_VERSION = 'm6-react-harness-20261101-v1'
PHASES = frozenset({'understanding','retrieval','solving','checking','committing'})

SAFE_AGENT_FAILURE_CODES = frozenset({
    'DEPENDENCY_UNAVAILABLE','CONTRACT_REJECTED','TIMEOUT','CAPABILITY_UNAVAILABLE',
    'DEADLINE_EXCEEDED','DEADLINE_OR_ATTEMPTS_EXHAUSTED',
    'MODEL_CALLS_PAUSED','MODEL_GRANT_INVALID','MODEL_GRANT_SCOPE_DENIED','MODEL_GRANT_CLOSED',
    'MODEL_NOT_CONFIGURED','MODEL_RETRIES_FORBIDDEN','MODEL_ENDPOINT_INVALID','MODEL_OVERRIDE_FORBIDDEN',
    'MODEL_PROFILE_UNVERIFIED','MODEL_CONTEXT_INVALID','MODEL_RESPONSE_INVALID','MODEL_OUTPUT_LIMIT',
    'MODEL_TIMEOUT','MODEL_TRANSPORT_ERROR','MODEL_BUDGET_EXHAUSTED','TOOL_BUDGET_EXHAUSTED',
    'COST_LIMIT','CONTEXT_LIMIT','CONTEXT_PROFILE_UNVERIFIED','DEPENDENCY_POLICY_UNAVAILABLE',
    'DEPENDENCY_CIRCUIT_OPEN','DEPENDENCY_QUEUE_FULL','NO_PROGRESS','MAX_ITERS',
    'REQUIREMENT_CHANGED','STALE_REQUIREMENT','STALE_RUN','LEASE_LOST','CANCELLED',
    'BUILD_RESULT_REQUIRED','BUILD_TARGET_UNAVAILABLE','BUILD_REVISION_TARGET_UNAVAILABLE',
    'BUILD_REVISION_RESULT_REQUIRED','SOLVER_POLICY_UNAVAILABLE','CITATION_NOT_OBSERVED','CITATION_RECHECK_FAILED',
    'KNOWLEDGE_EVIDENCE_REQUIRED','KNOWLEDGE_RETRIEVAL_FAILED',
    'INTERNAL_TERMINOLOGY_REJECTED','INVALID_TRUSTED_CONTEXT','DUPLICATE_TOOL_CALL_ID',
    'ARCHIVE_IDENTITY_MISMATCH','ARCHIVE_NOT_OBSERVED','CONTEXT_ACTIVATION_CONFLICT',
    'EXPERT_FAILED','EXPERT_MODEL_LIMIT','EXPERT_MODEL_PROFILE_CHANGED',
})


def safe_agent_failure_code(code):
    """Persist only owned technical codes, never provider text or exception messages."""
    if isinstance(code,str) and (code in SAFE_AGENT_FAILURE_CODES or re.fullmatch(r'MODEL_HTTP_[45][0-9]{2}',code)):
        return code
    return 'CONTRACT_REJECTED'


def validation_error_locations(error, allowed_fields):
    """Keep bounded schema locations/types; dictionary keys and submitted values stay private."""
    return [{'loc':[part if type(part) is int or part in allowed_fields else '<field>' for part in item['loc'][:8]],
             'type':item['type']} for item in error.errors(include_input=False,include_context=False,include_url=False)[:12]]


class AgentStop(Exception):
    def __init__(self, code, details=None):
        self.code, self.details = code, details or {}
        super().__init__(code)


@dataclass(frozen=True)
class AgentContext:
    user_id: UUID
    conversation_id: UUID
    run_id: UUID
    attempt_id: UUID
    worker_id: str
    fencing_token: int
    requirement_id: UUID
    requirement_revision_id: UUID
    source_message_id: UUID | None
    deadline_at: datetime
    permissions: frozenset[str] = frozenset({'catalog:read','knowledge:read','build:read','build:write','requirement:write','preference:read','preference:write','run:cancel','plan:read','plan:write','expert:dispatch','skill:read','skill:write'})
    capability: str = 'pc_diy'
    trace_id: str | None = None
    root_run_id: UUID | None = None
    task_id: UUID | None = None
    domain_key: str = 'pc_tower'
    purchase_budget_group_revision_id: UUID | None = None
    parent_turn_id: UUID | None = None
    actor_type: str = 'human'
    effect_policy: str = 'apply_current'
    source_occurrence_id: UUID | None = None
    slot_epoch: int | None = None
    run_kind: str = 'coordinator'
    expert_depth: int = 0


@dataclass(frozen=True)
class AgentPolicy:
    version: str = AGENT_POLICY_VERSION
    max_main_calls: int = 12
    max_total_calls: int = 20
    max_tool_calls: int = 40
    max_identical_calls: int = 2
    max_parallel_reads: int = 4
    deadline_seconds: int = 90
    read_recovery: bool = True


@dataclass
class AgentState:
    phase: str = 'understanding'
    tool_calls: int = 0
    main_calls: int = 0
    total_calls: int = 0
    progress_generation: int = 0
    observed_ids: set[str] = field(default_factory=set)
    evidence_ids: set[str] = field(default_factory=set)
    data: dict[str, Any] = field(default_factory=dict)


class ToolCall(Input):
    id: str = Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9_.:-]+$')
    name: str = Field(min_length=1,max_length=64,pattern=r'^[a-z][a-z0-9_]*$')
    arguments: dict[str,Any]


class ToolError(Input):
    code: str
    message: str
    retryable: bool = False
    details: dict[str,Any] = Field(default_factory=dict)


class ToolResult(Input):
    contract_version: Literal['1'] = '1'
    status: Literal['ok','partial','needs_clarification','error']
    data: dict[str,Any] | None = None
    error: ToolError | None = None
    evidence_refs: list[UUID] = Field(default_factory=list)
    requirement_revision_id: UUID | None = None

    @model_validator(mode='after')
    def envelope(self):
        if (self.status=='error') != (self.error is not None):raise ValueError('Invalid error envelope')
        if self.status=='error' and self.data is not None:raise ValueError('Error cannot carry successful data')
        if self.status!='error' and self.data is None:raise ValueError('Result data required')
        return self


@dataclass
class PreparedAction:
    result: ToolResult
    commit: Callable[[], Awaitable[ToolResult]]
    terminal: bool = False


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_model: type[BaseModel]
    output_schema: dict[str,Any]
    execute: Callable[[AgentContext, BaseModel], Awaitable[ToolResult | PreparedAction]]
    permissions: frozenset[str] = frozenset()
    allowed_phases: frozenset[str] = PHASES
    side_effect: bool = False
    timeout_seconds: float = 15
    max_output_bytes: int = 32768
    assert_output: Callable[[AgentContext, BaseModel, ToolResult], None] | None = None


from app.domain.personal_capabilities import SkillRef


class SelectedMethod(Input):
    ref: SkillRef
    origin: Literal['explicit_personal','explicit_platform','explicit_community']


class AgentTurnRequest(Input):
    source_message_id: UUID
    requirement_id: UUID
    expected_requirement_revision_id: UUID
    build_id: UUID | None = None
    expected_build_version_id: UUID | None = None
    mode: Literal['assist','generate','replace','knowledge'] = 'assist'
    replace_slot_keys: list[str] = Field(default_factory=list,max_length=32)
    selected_methods: list[SelectedMethod] = Field(default_factory=list,max_length=3,exclude_if=lambda value:not value)
    response_language: str | None = Field(default=None,pattern=r'^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$')
    locale_hint: str | None = Field(default=None,pattern=r'^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$')

    @model_validator(mode='after')
    def target(self):
        if len({m.ref.skill_id for m in self.selected_methods})!=len(self.selected_methods):
            raise ValueError('Duplicate selected method')
        if self.mode in {'generate','replace'} and self.build_id is None:
            raise ValueError('Build target required')
        if self.mode=='replace' and (self.expected_build_version_id is None or not self.replace_slot_keys):
            raise ValueError('Replacement scope and base required')
        return self


class AutomationAgentRequest(AgentTurnRequest):
    """Internal only: parsed after PG occurrence/consent ownership validation.

    Human HTTP endpoints still accept AgentTurnRequest and cannot submit this
    actor identity or replace a missing user message with a fabricated one.
    """
    source_message_id: None = None
    source_occurrence_id: UUID
    consent_event_id: UUID
