"""Public M1 projections: source values and qualifications stay separate."""
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.domain.read_contracts import READ_POLICY_VERSION

ReadStatus = Literal["reference_only", "eligible", "needs_verification", "excluded"]


class Projection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: UUID
    status: ReadStatus
    policy_version: str = READ_POLICY_VERSION
    limitations: list[str] = Field(default_factory=list)


class PriceRead(Projection):
    pricing_mode: Literal["reference", "current_purchase"]
    amount_minor: StrictInt | None = Field(default=None, gt=0, le=9007199254740991)
    currency: str = "CNY"
    price_kind: str | None = None
    selected_record_id: UUID | None = None
    is_estimated: bool = False
    confidence: str | None = None
    sales_unit: str = "catalog_sales_package"
    physical_units_per_package: int | None = None
    quantity_basis: str = "unknown_no_conversion_performed"
    captured_at: datetime | None = None
    record_created_at: datetime | None = None
    source: str | None = None
    source_url: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class ImageRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    association_id: UUID
    asset_id: UUID
    role: Literal["main", "detail"]
    sort_order: int
    file_key: str
    sha256: str
    mime_type: str
    width: int
    height: int
    byte_size: int
    image_layer: str
    borrowed: bool
    reference_product_id: UUID | None
    source_metadata: dict[str, Any]


class MediaRead(Projection):
    main_asset_id: UUID | None = None
    images: list[ImageRead] = Field(default_factory=list)


class MetricRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value_id: UUID
    selection_id: UUID | None = None
    is_current_selection: bool = False
    target_id: UUID
    metric_id: UUID
    run_id: UUID
    suite_id: UUID
    provider: Literal["passmark", "3dmark", "blender"]
    suite_code: str
    variant: str
    metric_code: str
    unit: str | None
    direction: str
    value: Decimal | None
    value_status: str
    value_kind: str
    usage_role: str
    identity_scope: str
    identity_status: str
    identity_cautions: list[str]
    identity_evidence: dict[str, Any]
    single_device_status: Literal["single_confirmed", "multiple_devices", "unknown"]
    comparison_group_id: str
    comparison_basis: dict[str, Any]
    is_estimated: bool
    confidence: str | None
    estimator_version: str | None
    calibration_version: str | None
    uncertainty_lower: Decimal | None
    uncertainty_upper: Decimal | None
    uncertainty_kind: str | None
    sample_count: int | None
    recommendation_eligible: bool
    hard_threshold_evidence: bool
    limitations: list[str]
    source_url: str | None
    retrieved_at: datetime | None
    evidence_refs: dict[str, Any]
    references: list[dict[str, Any]]
    calculation_metadata: dict[str, Any]


class PerformanceRead(Projection):
    metric_applicability: Literal["applicable", "not_applicable"] = "applicable"
    target_id: UUID | None = None
    primary: MetricRead | None = None
    metrics: list[MetricRead] = Field(default_factory=list)
    recommendation_eligible: bool = False
