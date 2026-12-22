"""Strict purchase-task contracts. Amounts are integer minor units, never model costs."""
from typing import Literal
from uuid import UUID
from pydantic import Field, model_validator
from app.domain.state_contracts import Input, Money, RequirementDraft

Domain = Literal['pc_tower','headphones','speakers','monitor','keyboard_custom','general_digital']

class TaskCreate(Input):
    source_message_id: UUID
    title: str = Field(min_length=1,max_length=200)
    domain_key: Domain = 'pc_tower'
    task_kind: Literal['new_build','upgrade','single_product','question'] = 'new_build'
    requirement_id: UUID | None = None
    draft: RequirementDraft | None = None

class FocusInput(Input):
    task_id: UUID
    expected_focus_version: int = Field(strict=True,ge=0)

class AllocationInput(Input):
    task_id: UUID
    expected_requirement_revision_id: UUID | None = None
    limit_minor: Money
    locked_by_user: bool = Field(default=True,strict=True)

class BudgetInput(Input):
    source_message_id: UUID
    total_limit_minor: Money
    unallocated_minor: Money = 0
    fixed_cost_minor: Money = 0
    owned_items_distinct_confirmed: bool = Field(default=False,strict=True)
    currency: Literal['CNY'] = 'CNY'
    pricing_mode: Literal['reference','current_purchase'] = 'reference'
    allocations: list[AllocationInput] = Field(min_length=1,max_length=32)

    @model_validator(mode='after')
    def amounts(self):
        if len({a.task_id for a in self.allocations}) != len(self.allocations):
            raise ValueError('预算分配不能重复任务')
        if sum(a.limit_minor for a in self.allocations)+self.unallocated_minor+self.fixed_cost_minor != self.total_limit_minor:
            raise ValueError('分配、未分配和固定费用之和必须等于总预算')
        return self

class BudgetCreate(BudgetInput):
    conversation_id: UUID
    purpose: Literal['simultaneous_purchase','alternatives']

    @model_validator(mode='after')
    def purchase_purpose(self):
        if self.purpose!='simultaneous_purchase':
            raise ValueError('互斥方案请保存在同一任务的多个候选或版本中，不创建采购预算组')
        return self

class AllocationExit(Input):
    task_id: UUID
    expected_requirement_revision_id: UUID | None = None

class BudgetRevise(BudgetInput):
    expected_budget_group_revision_id: UUID
    detach_allocations: list[AllocationExit] = Field(default_factory=list,max_length=32)

    @model_validator(mode='after')
    def explicit_exits(self):
        exits=[a.task_id for a in self.detach_allocations]
        if len(set(exits))!=len(exits) or set(exits)&{a.task_id for a in self.allocations}:
            raise ValueError('移出任务不能重复或仍保留在分配中')
        return self

class GroupResultCreate(Input):
    budget_group_id: UUID
    budget_group_revision_id: UUID
    expected_result_version_id: UUID | None = None
    result_ids: list[UUID] = Field(max_length=32)

    @model_validator(mode='after')
    def unique(self):
        if len(set(self.result_ids)) != len(self.result_ids): raise ValueError('结果不可重复')
        return self

class TaskRequirementRevise(Input):
    expected_requirement_revision_id: UUID
    source_message_id: UUID
    draft: RequirementDraft
