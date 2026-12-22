"""M5 trusted solver snapshots, separate from untrusted HTTP/model inputs."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.hardware_checks import CheckOptions, RuleFact
from app.domain.state_contracts import Input, RequirementDraft


SOLVER_POLICY_VERSION = 'm5-cpsat-20261111-v5'
TIERS = ('verified', 'policy_reference', 'conditional_reference')
CORE_ROLES = ('CPU', 'Motherboard', 'PSU', 'PCCase', 'CPUCooler')


def supporting_specs(category, specs):
    """Comparable catalog features used for trade-offs within a part category."""
    caps = {
        'Motherboard': {'ram_slots': 4},
        'PSU': {'wattage_w': 1000},
        'RAM': {'speed_mt_s': 8000},
        'Storage': {'pcie_generation': 5},
    }.get(category, {})
    values = {}
    for field, cap in caps.items():
        try:
            value = Decimal(str(specs.get(field)))
        except InvalidOperation:
            continue
        if value.is_finite() and value > 0:
            values[field] = int(min(value, cap) * 100 / cap)
    if category == 'Motherboard':
        if isinstance(specs.get('m2_slots'), list):
            values['m2_slots'] = min(len(specs['m2_slots']), 4) * 25
        wireless = str(specs.get('wireless_networking') or '').strip().casefold()
        if wireless in {'none', 'no', 'no wi-fi', 'no wifi'}:
            values['wireless_networking'] = 0
        elif re.fullmatch(r'wi-?fi(?:\s+\d+e?)?|802\.11[a-z]+', wireless):
            values['wireless_networking'] = 100
    if category == 'Storage' and specs.get('bus') == 'SATA':
        values['pcie_generation'] = 0
    return values


@dataclass(frozen=True)
class Candidate:
    key: str
    product_id: UUID
    category: str
    name: str
    specs: dict[str, Any]
    spec_revision: int = 1
    acquisition: str = 'new'
    unit_price_minor: int | None = None
    units_per_package: int | None = 1
    owned_units: int = 0
    max_purchase: int = 8
    max_installed: int = 8
    locked_quantity: int | None = None
    tier: str = 'conditional_reference'
    family: str = ''
    price: dict[str, Any] = field(default_factory=dict)
    performance: dict[str, Any] = field(default_factory=dict)
    utility: dict[str, Any] = field(default_factory=dict)
    missing_fields: tuple[str, ...] = ()
    manufacturer_id: UUID | None = None
    manufacturer_name: str | None = None
    source: dict[str, Any] = field(default_factory=dict)
    parent_key: str | None = None
    resource_key: str | None = None
    # Included resources are supplied per purchased/owned parent package; never
    # carry an independent price. Their source identity must be validated.
    supplied_per_parent: int = 0


@dataclass(frozen=True)
class Selection:
    key: str
    purchase_quantity: int
    installed_quantity: int


@dataclass(frozen=True)
class ReplacementScope:
    """Selected old slots authorize categories; all other slots are frozen."""
    categories: frozenset[str]
    retained: dict[str, dict[str, Any]]

    def permits(self, candidate: Candidate, parent: Candidate | None = None) -> bool:
        if candidate.acquisition != 'included':
            return candidate.key in self.retained or candidate.category in self.categories
        if parent is None or parent.acquisition == 'included':
            return False
        retained_parent = self.retained.get(parent.key)
        if retained_parent is not None:
            return candidate.resource_key in retained_parent['installed_components']
        return parent.category in self.categories


@dataclass(frozen=True)
class CandidateSnapshot:
    requirement: RequirementDraft
    candidates: tuple[Candidate, ...]
    facts: tuple[RuleFact, ...] = ()
    options: dict[str, Any] = field(default_factory=dict)
    data_versions: dict[str, str] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    requirement_revision_id: UUID | None = None
    preference_snapshot: dict[str, Any] = field(default_factory=dict)
    replacement_scope: ReplacementScope | None = None


@dataclass(frozen=True)
class SolverPolicy:
    version: str = SOLVER_POLICY_VERSION
    time_limit_seconds: float = 12.0
    max_results: int = 3
    max_finalizations: int = 24
    random_seed: int = 17
    workers: int = 1
    utility_scale: int = 1_000_000
    max_verified_fraction: float = .25
    conditional_reserved_seconds: float = 4.0
    # Bounded scopes, not a claim about the entire catalog.
    initial_per_role: int = 12
    expanded_per_role: int = 30
    # Published, saturating reference targets, never implicit hard requirements.
    reference_ram_gb: int = 16
    reference_storage_gb: int = 512
    reference_memory_form: str = 'DIMM'
    interactive_system_storage_type: str = 'SSD'
    reference_resource_scale: int = 1000
    budget_target_percent: int = 80
    workload_budget_minor: int = 800_000
    workload_ram_gb: int = 32
    workload_storage_gb: int = 1000  # Catalog GB are decimal: 1 TB = 1000 GB.
    headroom_load_percent: int = 75


def capacity_reference(requirement, category, policy):
    if category == 'RAM' and requirement.ram_configuration:
        exact = requirement.ram_configuration
        return exact.module_capacity_gb * exact.module_count
    reference=policy.reference_ram_gb if category=='RAM' else policy.reference_storage_gb
    if (requirement.budget_minor is not None and requirement.budget_minor>=policy.workload_budget_minor
            and not requirement.owned_items and not requirement.locked_items and not requirement.allowed_change_categories
            and any(requirement.usage_weights.get(k,0)>0 for k in ('gaming','editing'))):
        reference=policy.workload_ram_gb if category=='RAM' else policy.workload_storage_gb
    return max(reference,requirement.minimum_capacities.get(category,0))


class OptimizeRequest(Input):
    expected_requirement_revision_id: UUID
    expected_build_version_id: UUID | None = None
    build_id: UUID | None = None
    replace_slot_keys: list[str] = Field(default_factory=list, max_length=32)
    max_results: int = Field(default=3, strict=True, ge=1, le=3)
    selected_result_index: int = Field(default=0, strict=True, ge=0, le=2)
    expected_solution_sha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    verified_only: bool = Field(default=False, strict=True)
    options: CheckOptions = Field(default_factory=CheckOptions)

    @model_validator(mode='after')
    def replacement(self):
        if self.replace_slot_keys and self.expected_build_version_id is None:
            raise ValueError('Replacement requires a current version')
        if len(set(self.replace_slot_keys)) != len(self.replace_slot_keys):
            raise ValueError('Duplicate replacement slot')
        if self.selected_result_index >= self.max_results:
            raise ValueError('Selected result exceeds requested result count')
        return self
