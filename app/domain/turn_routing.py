"""Strict, authority-free route proposals. IDs remain service-validated references."""
from typing import Literal
from uuid import UUID
from pydantic import Field, field_validator, model_validator
from app.domain.state_contracts import Input, Money, RequirementDraft, StateError
from app.domain.identity_contracts import validate_title


class TurnInput(Input):
    client_message_id: str = Field(min_length=1,max_length=128)
    text: str = Field(min_length=1,max_length=32000)
    expected_focus_version: int = Field(strict=True,ge=0)
    target_task_id: UUID | None = None
    reply_to_message_id: UUID | None = None
    model_id: str | None = Field(default=None,min_length=1,max_length=100,exclude_if=lambda value:value is None)


class ResultCommandInput(Input):
    client_message_id: str = Field(min_length=1,max_length=128)
    result_id: UUID
    expected_requirement_revision_id: UUID
    expected_build_version_id: UUID
    slot_key: str = Field(min_length=1,max_length=100)
    operation: Literal['replace','lock','unlock']


from app.domain.agent_contracts import SelectedMethod


class TaskAgentInput(Input):
    source_message_id: UUID
    expected_requirement_revision_id: UUID
    mode: Literal['auto','assist','generate','replace','knowledge'] = 'auto'
    build_id: UUID | None = None
    expected_build_version_id: UUID | None = None
    replace_slot_keys: list[str] = Field(default_factory=list,max_length=32)
    selected_methods: list[SelectedMethod] = Field(default_factory=list,max_length=3,exclude_if=lambda value:not value)
    @model_validator(mode='after')
    def automatic_scope(self):
        if self.mode=='auto' and (self.build_id is not None or self.expected_build_version_id is not None or self.replace_slot_keys):
            raise ValueError('Automatic execution uses the server-owned route binding')
        return self


class RouteAction(Input):
    action_key: str = Field(min_length=1,max_length=100)
    intent: Literal['create_task','revise_task','ask','compare','cancel','resume']
    execution_intent: Literal['assist','generate','knowledge'] = 'assist'
    target_task_id: UUID | None = None
    capability: Literal['pc_diy','single_device','keyboard_custom','unsupported']
    domain_key: Literal['pc_tower','headphones','speakers','monitor','keyboard_custom','general_digital']
    title: str = Field(min_length=1,max_length=200)
    budget_minor: Money | None = None
    usage_weights: dict[str,float] = Field(default_factory=dict)
    source_text: str = Field(min_length=1,max_length=32000)
    @field_validator('usage_weights',mode='before')
    @classmethod
    def weights(cls,value):
        return RequirementDraft.weights(value)
    @model_validator(mode='after')
    def target(self):
        if self.intent!='create_task' and self.target_task_id is None:raise ValueError('Existing task required')
        return self


class RouteProposal(Input):
    schema_version: Literal['route-v1'] = 'route-v1'
    conversation_title: str | None = Field(default=None,min_length=1,max_length=40)
    conversation_answer: str | None = Field(default=None,min_length=1,max_length=32000)
    actions: list[RouteAction] = Field(default_factory=list,max_length=8)
    uncertainties: list[str] = Field(default_factory=list,max_length=8)
    shared_total_minor: Money | None = None
    budget_purpose: Literal['simultaneous_purchase'] | None = None
    @field_validator('conversation_title')
    @classmethod
    def short_title(cls,value):
        try:return validate_title(value) if value is not None else None
        except StateError:raise ValueError('Invalid conversation title') from None
    @model_validator(mode='after')
    def distinct(self):
        if self.conversation_answer is None and not self.actions and not self.uncertainties:
            raise ValueError('Route requires an answer, actions or clarification')
        if self.conversation_answer is not None:
            if not self.conversation_answer.strip():raise ValueError('Conversation answer cannot be blank')
            if self.actions or self.uncertainties or self.shared_total_minor is not None or self.budget_purpose is not None:
                raise ValueError('Conversation answer cannot authorize task mutations or clarification')
        if len({a.action_key for a in self.actions})!=len(self.actions):raise ValueError('Duplicate route action')
        targets=[a.target_task_id for a in self.actions if a.target_task_id is not None]
        if len(set(targets))!=len(targets):raise ValueError('Duplicate task mutation target')
        if self.shared_total_minor is not None and (not self.actions or any(a.budget_minor is None for a in self.actions)
                or sum(a.budget_minor for a in self.actions)>self.shared_total_minor):raise ValueError('Invalid shared allocation')
        if self.shared_total_minor is not None and self.budget_purpose!='simultaneous_purchase':raise ValueError('Shared budget requires simultaneous purchase intent')
        return self
