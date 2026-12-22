"""M0/M1 shared read boundary and deterministic error vocabulary."""
from dataclasses import dataclass, field
from typing import Any

CATEGORIES = ("CPU", "Motherboard", "GPU", "RAM", "Storage", "PSU", "CPUCooler", "PCCase", "CaseFan")
READ_POLICY_VERSION = "m1-authoritative-reads-20261030-v1"
PERFORMANCE_POLICY_VERSION = "m1-reviewed-identities-20261031-v3"
ERRORS = {
    "INVALID_ARGUMENT": (422, False),
    "PRODUCT_NOT_FOUND": (404, False),
    "PRODUCT_INACTIVE": (409, False),
    "DATA_INCONSISTENCY": (409, False),
    "DEPENDENCY_UNAVAILABLE": (503, True),
    "UNSUPPORTED_SCHEMA": (503, False),
}


class ReadError(Exception):
    def __init__(self, code: str, message: str, **details: Any):
        if code not in ERRORS:
            raise ValueError("Unregistered read error code")
        self.code = code
        self.message = message
        self.details = details
        self.http_status, self.retryable = ERRORS[code]
        super().__init__(message)


@dataclass(frozen=True)
class ProductBundle:
    product: dict[str, Any]
    specs: dict[str, Any] | None = None
    identifiers: list[dict[str, Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    reference_prices: list[dict[str, Any]] = field(default_factory=list)
    price_estimates: list[dict[str, Any]] = field(default_factory=list)
    offers: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    images: list[dict[str, Any]] = field(default_factory=list)
    performance: list[dict[str, Any]] = field(default_factory=list)
    benchmark_references: list[dict[str, Any]] = field(default_factory=list)
    price_reference_anchors: list[dict[str, Any]] = field(default_factory=list)
    snapshot: dict[str, Any] = field(default_factory=dict)
