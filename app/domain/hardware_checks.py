"""Shared deterministic M3 inputs; catalog facts are supplied by trusted adapters."""
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.domain.state_contracts import Input

RULE_VERSION='m3-compatibility-20261101-v1'
POWER_POLICY_VERSION='m3-dc-budget-20261101-v1'


@dataclass(frozen=True)
class InstalledPart:
    instance_id: UUID
    product_id: UUID
    category: str
    name: str
    specs: dict[str,Any]
    installed_quantity: int = 1
    acquisition: str = 'new'
    locked: bool = False
    slot_key: str | None = None
    parent_instance_id: UUID | None = None
    included_resource_key: str | None = None
    manufacturer_name: str | None = None


@dataclass(frozen=True)
class RuleFact:
    id: UUID
    product_id: UUID
    kind: str  # cpu_support, power, installation
    predicate: str
    value: dict[str,Any]
    scope: dict[str,Any]
    status: str
    fact_version: str
    evidence_id: UUID | None = None
    evidence: dict[str,Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CheckContext:
    parts: tuple[InstalledPart,...]
    requirement: dict[str,Any]
    facts: tuple[RuleFact,...] = ()
    fact_generation: str = 'no-approved-supplement'
    options: dict[str,Any] = field(default_factory=dict)
    requirement_revision_id: UUID | None = None
    data_versions: dict[str,str] = field(default_factory=dict)


@dataclass(frozen=True)
class RuleCheck:
    rule_id: str
    status: str
    severity: str
    reason_code: str
    subject_ids: tuple[UUID,...] = ()
    facts: dict[str,Any] = field(default_factory=dict)
    evidence_ids: tuple[UUID,...] = ()
    assumptions: tuple[str,...] = ()
    applicability: str = 'applicable'
    rule_version: str = RULE_VERSION

    def as_dict(self):return asdict(self)


class CheckItem(Input):
    instance_id: UUID
    product_id: UUID
    installed_quantity: int = Field(strict=True,ge=1,le=1024)
    acquisition: Literal['owned','new'] = 'new'
    locked: bool = Field(default=False,strict=True)
    slot_key: str | None = Field(default=None,max_length=100)


class CheckOptions(Input):
    board_revision: str | None = Field(default=None,max_length=100)
    cpu_stepping: str | None = Field(default=None,max_length=100)
    current_bios: str | None = Field(default=None,max_length=100)
    installation_mode: str = Field(default='standard',min_length=1,max_length=100)
    allow_bios_upgrade: bool = Field(default=False,strict=True)
    bios_upgrade_method_confirmed: bool = Field(default=False,strict=True)
    required_display_port: str | None = Field(default=None,max_length=50)
    psu_upgrade_allowed: bool = Field(default=False,strict=True)


class HardwareCheckRequest(Input):
    expected_requirement_revision_id: UUID
    items: list[CheckItem] = Field(min_length=1,max_length=64)
    options: CheckOptions = Field(default_factory=CheckOptions)

    @model_validator(mode='after')
    def unique_instances(self):
        if len({x.instance_id for x in self.items})!=len(self.items):raise ValueError('Duplicate installation instance')
        return self


def aggregate_checks(checks):
    """A known hard conflict outranks unknowns; retain each original check."""
    applicable=[c for c in checks if c.applicability=='applicable']
    if any(c.status=='fail' for c in applicable):return 'fail'
    if any(c.status=='unknown' and c.severity!='advisory' for c in applicable):return 'unknown'
    if any(c.status in {'warning','policy_assumed'} for c in applicable):return 'warning'
    return 'pass'
