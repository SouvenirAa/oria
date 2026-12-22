"""M2 shared trusted identity and versioned business inputs."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import math
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator, model_validator
from app.domain.read_contracts import CATEGORIES

MAX_SAFE_MINOR = 9007199254740991
Money = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_MINOR)]
Category = Literal['CPU','GPU','Motherboard','RAM','Storage','PSU','CPUCooler','PCCase','CaseFan']
StorageType = Literal['SSD', 'HDD', 'SSHD']


@dataclass(frozen=True)
class TrustedPrincipal:
    issuer: str
    subject: str
    display_name: str | None = None


class StateError(Exception):
    def __init__(self, code, message, http_status=409, **details):
        self.code, self.message, self.http_status, self.details = code, message, http_status, details
        self.retryable = http_status == 503
        super().__init__(message)


def canonical_hash(value):
    if isinstance(value, BaseModel): value = value.model_dump(mode='json')
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str, allow_nan=False).encode()).hexdigest()


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class MessageInput(Input):
    text: str = Field(min_length=1, max_length=32000)
    client_message_id: str | None = Field(default=None, min_length=1, max_length=128)


class PreferenceInput(Input):
    expected_version: int = Field(strict=True, ge=0)
    value: StrictStr | list[StrictStr] | StrictBool | None
    source_message_id: UUID
    state: Literal['active','revoked'] = 'active'

    @field_validator('value')
    @classmethod
    def bounded_value(cls,value):
        if isinstance(value,str) and len(value)>256 or isinstance(value,list) and (len(value)>64 or any(len(x)>256 for x in value)):
            raise ValueError('Preference value too large')
        return value


class OwnedItem(Input):
    product_id: UUID
    quantity: int = Field(strict=True, ge=1, le=32)
    locked: bool = Field(default=False, strict=True)
    acquisition: Literal['owned','new'] = 'owned'


class FieldProvenance(Input):
    source_kind: Literal['explicit_user','clarification','owned_state','preference','assumption']
    message_id: UUID | None = None
    source_span: str | None = Field(default=None,max_length=2000)
    reason: str | None = Field(default=None,max_length=2000)


class TaskPreferenceException(Input):
    preference_id: UUID
    revision_id: UUID
    source_message_id: UUID
    source_text: str = Field(min_length=1,max_length=4000)
    explicit_override: Literal[True]


class RamConfiguration(Input):
    module_capacity_gb: int = Field(strict=True, ge=1, le=1024)
    module_count: int = Field(strict=True, ge=1, le=32)


class RequirementDraft(Input):
    capability: Literal['pc_diy'] = 'pc_diy'
    budget_minor: Money | None = None
    currency: Literal['CNY'] = 'CNY'
    pricing_mode: Literal['reference','current_purchase'] = 'reference'
    budget_scope: Literal['tower','tower_and_extras'] = 'tower'
    recipient: Literal['self','other'] = 'self'
    preference_exceptions: list[TaskPreferenceException] = Field(default_factory=list,max_length=32)
    included_categories: list[Category] = Field(default_factory=list)
    usage_weights: dict[str, float] = Field(default_factory=dict)
    games: list[str] = Field(default_factory=list)
    applications: list[str] = Field(default_factory=list)
    resolution: str | None = None
    target_fps: int | None = Field(default=None,strict=True,gt=0,le=1000)
    required_brands: list[UUID] = Field(default_factory=list)
    excluded_brands: list[UUID] = Field(default_factory=list)
    must_have_features: list[str] = Field(default_factory=list)
    minimum_capacities: dict[Category, int] = Field(default_factory=dict)
    required_storage_type: StorageType | None = Field(default=None, exclude_if=lambda value: value is None)
    ram_configuration: RamConfiguration | None = None
    size_limits: dict[str, float] = Field(default_factory=dict)
    color: str | None = None
    noise_preference: Literal['quiet','balanced','performance'] | None = None
    appearance: str | None = None
    upgrade_preference: str | None = None
    quality_priority_categories: list[Literal['Motherboard','PSU','RAM','Storage','CPUCooler','PCCase']] = Field(default_factory=list,max_length=6)
    owned_items: list[OwnedItem] = Field(default_factory=list)
    locked_items: list[UUID] = Field(default_factory=list)
    allowed_change_categories: list[Category] = Field(default_factory=list)
    allow_discrete_gpu: bool = Field(default=True,strict=True)
    require_integrated_graphics: bool = Field(default=False,strict=True)
    allow_overclock: bool = Field(default=False,strict=True)
    power_mode: Literal['stock','pbo','unlocked'] = 'stock'
    assumptions: list[str] = Field(default_factory=list)
    field_provenance: dict[str,FieldProvenance] = Field(default_factory=dict)

    @field_validator('usage_weights', mode='before')
    @classmethod
    def weights(cls,value):
        if not isinstance(value,dict) or set(value)-{'gaming','office','compute','rendering','editing','storage','general'}:
            raise ValueError('Unknown usage key')
        if any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for v in value.values()) or value and not any(value.values()):
            raise ValueError('Expected finite nonnegative user preference weights')
        return value

    @field_validator('size_limits','minimum_capacities',mode='before')
    @classmethod
    def positive_specs(cls,value):
        if not isinstance(value,dict) or any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in value.values()):
            raise ValueError('Expected finite positive limits')
        return value

    @model_validator(mode='after')
    def consistent(self):
        if set(self.required_brands)&set(self.excluded_brands): raise ValueError('Conflicting brand constraints')
        if len({x.product_id for x in self.owned_items})!=len(self.owned_items): raise ValueError('Duplicate owned product')
        if self.power_mode!='stock' and not self.allow_overclock: raise ValueError('Power mode requires explicit overclock permission')
        if any(not key.startswith('/') or key.split('/')[1] not in type(self).model_fields or key.startswith('/field_provenance') for key in self.field_provenance):
            raise ValueError('Provenance path must identify a requirement field')
        return self


class RequirementCreate(Input):
    conversation_id: UUID
    draft: RequirementDraft
    source_message_id: UUID | None = None


class RequirementRevise(Input):
    expected_requirement_revision_id: UUID
    draft: RequirementDraft
    source_message_id: UUID | None = None


class BuildCreate(Input):
    conversation_id: UUID
    requirement_id: UUID
    title: str | None = Field(default=None,max_length=200)


class VersionPointer(Input):
    expected_version_id: UUID | None = None
    version_id: UUID


class ComponentDraft(Input):
    resource_key: str = Field(min_length=1,max_length=100)
    component_product_id: UUID | None = None
    resource_type: Literal['fan','memory_module','included_cooler','included_psu']
    resource_unit: Literal['fan','module','piece']
    available_quantity: int = Field(strict=True,ge=0,le=1024)
    installed_quantity: int = Field(strict=True,ge=0,le=1024)
    source_evidence_id: UUID | None = None
    resource_snapshot: dict[str,Any]

    @model_validator(mode='after')
    def quantity(self):
        if self.installed_quantity>self.available_quantity:raise ValueError('Installed quantity exceeds resources')
        return self


class BuildItemDraft(Input):
    position: int = Field(strict=True,gt=0,le=1024)
    slot_key: str = Field(min_length=1,max_length=100)
    category: Category
    product_id: UUID
    purchase_quantity: int = Field(strict=True,ge=0,le=1024)
    purchase_unit: Literal['piece','kit','pack']
    installed_quantity: int = Field(strict=True,ge=0,le=1024)
    installed_unit: Literal['piece','module','fan']
    units_per_sales_unit: int | None = Field(default=None,strict=True,gt=0,le=1024)
    acquisition: Literal['owned','new']
    locked: bool = Field(default=False,strict=True)
    unit_price_minor: Money | None = None
    purchase_cost_minor: Money | None = None
    price_kind: str | None = None
    reference_price_id: UUID | None = None
    price_estimate_id: UUID | None = None
    price_observation_id: UUID | None = None
    benchmark_value_id: UUID | None = None
    spec_revision: int = Field(strict=True,gt=0)
    fact_snapshot: dict[str,Any]
    components: list[ComponentDraft] = Field(default_factory=list)

    @model_validator(mode='after')
    def quantities_and_cost(self):
        if sum(x is not None for x in (self.reference_price_id,self.price_estimate_id,self.price_observation_id))>1:raise ValueError('Multiple price sources')
        expected=0 if self.acquisition=='owned' else None if self.unit_price_minor is None else self.unit_price_minor*self.purchase_quantity
        if expected is not None and expected>MAX_SAFE_MINOR:raise ValueError('Amount overflow')
        if self.acquisition=='owned' and self.purchase_quantity!=0 or self.acquisition=='new' and self.purchase_quantity<1:raise ValueError('Acquisition quantity mismatch')
        if self.purchase_cost_minor!=expected:raise ValueError('Purchase cost mismatch')
        if self.acquisition=='new' and self.units_per_sales_unit is not None and self.installed_quantity>self.purchase_quantity*self.units_per_sales_unit:raise ValueError('Installed resources exceed package')
        if len({x.resource_key for x in self.components})!=len(self.components):raise ValueError('Duplicate component resource')
        return self


class EvaluationDraft(Input):
    evaluation_kind: Literal['compatibility','power','budget','purchase','performance']
    rule_id: str
    rule_version: str
    status: Literal['pass','fail','unknown','policy_assumed','warning','available','estimated','missing']
    applicability: Literal['applicable','not_applicable'] = 'applicable'
    severity: Literal['blocking','verification','advisory']
    result: dict[str,Any]
    evidence_ids: list[UUID] = Field(default_factory=list)

    @model_validator(mode='after')
    def kind_status(self):
        allowed={'compatibility':{'pass','fail','unknown','policy_assumed'},'power':{'pass','warning','fail','unknown'},
                 'budget':{'pass','fail','unknown'},'purchase':{'pass','fail','unknown'},'performance':{'available','estimated','missing','pass','fail','unknown'}}
        if self.status not in allowed[self.evaluation_kind]:raise ValueError('Status is not valid for this evaluation kind')
        return self


class BuildDraft(Input):
    result_kind: Literal['reference_build','needs_verification']
    pricing_mode: Literal['reference','current_purchase']
    currency: Literal['CNY'] = 'CNY'
    new_purchase_total_minor: Money | None
    reference_total_minor: Money | None = None
    current_purchase_total_minor: Money | None = None
    data_versions: dict[str,str] = Field(min_length=1)
    result_summary: dict[str,Any]
    items: list[BuildItemDraft] = Field(min_length=1)
    evaluations: list[EvaluationDraft] = Field(default_factory=list)

    @model_validator(mode='after')
    def totals(self):
        if len({i.position for i in self.items})!=len(self.items):raise ValueError('Duplicate position')
        costs=[x.purchase_cost_minor for x in self.items]
        total=sum(costs) if all(x is not None for x in costs) else None
        if total is not None and total>MAX_SAFE_MINOR or self.new_purchase_total_minor!=total:raise ValueError('Total mismatch')
        if self.pricing_mode=='reference' and self.reference_total_minor!=total or self.pricing_mode=='current_purchase' and self.current_purchase_total_minor!=total:raise ValueError('Pricing mode total mismatch')
        return self
