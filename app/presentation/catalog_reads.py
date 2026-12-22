"""Public, read-only M1 HTTP surface; no model/ingestion/write routes."""
from typing import Annotated, Any, Literal
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, StrictInt

from app.domain.read_projections import PriceRead, MediaRead
from app.presentation.performance_display import PerformanceDisplay, performance_display

Category = Literal["CPU", "Motherboard", "GPU", "RAM", "Storage", "PSU", "CPUCooler", "PCCase", "CaseFan"]
MAX_SAFE_INTEGER = 2**53 - 1


class ProductSummary(BaseModel):
    id: UUID
    category: Category
    manufacturer_id: UUID | None = None
    manufacturer_name: str | None = None
    name: str
    model: str | None = None
    series: str | None = None
    variant: str | None = None
    status: Literal["catalogued", "inactive"]
    spec_revision: int = Field(gt=0)
    default_price_minor: StrictInt | None = Field(default=None, gt=0, le=MAX_SAFE_INTEGER)
    default_price_kind: str | None = None
    default_price_currency: str = Field(pattern=r"^[A-Z]{3}$")
    main_image_asset_id: UUID | None = None
    benchmark_target_id: UUID | None = None
    default_benchmark_value_id: UUID | None = None
    default_benchmark_score: Decimal | None = None
    default_benchmark_kind: str | None = None
    default_benchmark_confidence: str | None = None
    default_benchmark_eligible: bool
    created_at: datetime


class ProductPage(BaseModel):
    items: list[ProductSummary]
    next_cursor: str | None
    snapshot: dict[str, Any]
    sort: str
    capacity_semantics: str
    scope: str


class ResolutionRead(BaseModel):
    status: Literal["resolved", "ambiguous", "not_found", "scope_only"]
    resolution_route: str
    query: str
    candidates: list[ProductSummary]
    snapshot: dict[str, Any]
    required_disambiguation: list[str]
    excluded_inactive: int = 0
    similarity_used: bool = False
    dictionary_release_id: UUID | None = None
    manufacturer_candidates: list[dict[str, Any]] = Field(default_factory=list)
    concept_candidates: list[dict[str, Any]] = Field(default_factory=list)


class QualificationRead(BaseModel):
    catalog: str
    price: str
    performance: Literal["available", "unavailable", "not_applicable"]
    compatibility: Literal["needs_verification"]
    limitations: list[str]


class ProductRead(BaseModel):
    product: ProductSummary
    specs: dict[str, Any] | None
    identifiers: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    price: PriceRead
    media: MediaRead
    performance: PerformanceDisplay
    qualification: QualificationRead
    snapshot: dict[str, Any]
    policy_version: str


class HistoricalProductRead(BaseModel):
    scope: Literal['historical_version_context']
    build_version_id: UUID
    frozen_item: dict[str, Any]
    current_catalog: ProductRead


def service(request: Request):
    return request.app.state.catalog_read_service


router = APIRouter(prefix="/v1/products", tags=["public-catalog"])


@router.get("", response_model=ProductPage)
async def list_products(
    category: Category | None = None, manufacturer_id: UUID | None = None,
    max_price_minor: Annotated[int | None, Query(ge=0, le=MAX_SAFE_INTEGER)] = None,
    memory_type: Annotated[str | None, Query(max_length=32)] = None,
    capacity_gb: Annotated[Decimal | None, Query(gt=0, le=10**9)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    reads=Depends(service),
):
    return await reads.list_products(category=category, manufacturer_id=manufacturer_id,
        max_price_minor=max_price_minor, memory_type=memory_type, capacity_gb=capacity_gb,
        limit=limit, cursor=cursor)


@router.get("/resolve", response_model=ResolutionRead)
async def resolve(
    query: Annotated[str, Query(min_length=1, max_length=512)],
    category: Category | None = None, manufacturer_id: UUID | None = None,
    scheme: Annotated[str | None, Query(max_length=32)] = None,
    reads=Depends(service),
):
    return await reads.resolve(query, category=category, manufacturer_id=manufacturer_id, scheme=scheme)


@router.get("/{product_id}", response_model=ProductRead)
async def product(product_id: UUID, pricing_mode: Literal["reference", "current_purchase"] = "reference", reads=Depends(service)):
    result = await reads.product(product_id, pricing_mode=pricing_mode)
    display = performance_display(result["performance"])
    availability = "not_applicable" if result["performance"].metric_applicability == "not_applicable" else "available" if display.visible else "unavailable"
    return result | {"performance": display, "qualification": result["qualification"] | {"performance": availability}}


@router.get("/{product_id}/price", response_model=PriceRead)
async def price(product_id: UUID, pricing_mode: Literal["reference", "current_purchase"] = "reference", reads=Depends(service)):
    return await reads.product(product_id, pricing_mode=pricing_mode, component="price")


@router.get("/{product_id}/media", response_model=MediaRead)
async def media(product_id: UUID, reads=Depends(service)):
    return await reads.product(product_id, component="media")


@router.get("/{product_id}/performance", response_model=PerformanceDisplay)
async def performance(product_id: UUID, reads=Depends(service)):
    return performance_display(await reads.product(product_id, component="performance"))
