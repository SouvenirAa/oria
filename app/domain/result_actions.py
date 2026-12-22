"""Structured controls; assistant replacement also records its user request."""
from typing import Literal
from uuid import UUID
from pydantic import Field
from app.domain.state_contracts import Input, Money


class ResultContext(Input):
    result_id: UUID
    expected_requirement_revision_id: UUID
    expected_build_version_id: UUID
    slot_key: str = Field(min_length=1, max_length=100)


class ResultAction(ResultContext):
    operation: Literal['lock', 'unlock', 'replace_assistant']


class ReplacementCandidates(ResultContext):
    query: str = Field(default='', max_length=200)
    page: int = Field(default=1, strict=True, ge=1, le=10000)
    page_size: int = Field(default=12, strict=True, ge=1, le=50)


class ReplacementPreview(ResultContext):
    product_id: UUID
    installed_quantity: int | None = Field(default=None, strict=True, ge=1, le=1024)
    budget_minor: Money | None = None


class ReplacementApply(ReplacementPreview):
    expected_preview_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
