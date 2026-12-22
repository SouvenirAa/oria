"""User-facing performance data; provenance and adjudication remain in the read model."""
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.domain.read_projections import PerformanceRead


class DisplayMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value_id: UUID
    label: str
    value: Decimal
    unit: str | None
    provider_label: str
    suite_code: str
    variant: str
    metric_code: str
    comparison_group_id: str
    source_url: str | None


class PerformanceDisplay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: UUID
    visible: bool
    primary: DisplayMetric | None
    metrics: list[DisplayMetric]


def performance_display(performance: PerformanceRead) -> PerformanceDisplay:
    labels = {"cpu_mark": "CPU综合性能", "single_thread_rating": "CPU单线程性能",
              "disk_mark": "存储性能", "g3d_mark": "图形性能"}
    metrics = []
    for metric in performance.metrics:
        if (metric.value is None or metric.value <= 0 or metric.value_status != "valid"
                or metric.identity_status not in ("confirmed", "confirmed_reference")
                or metric.single_device_status == "multiple_devices"
                or "source_value_or_run_not_valid" in metric.limitations
                or metric.is_estimated and not metric.recommendation_eligible):
            continue
        metrics.append(DisplayMetric(value_id=metric.value_id, label=labels.get(metric.metric_code, metric.metric_code),
            value=metric.value, unit=metric.unit,
            provider_label="性能参考" if metric.is_estimated or metric.identity_scope == "approved_storage_model_proxy" else {"passmark": "PassMark", "3dmark": "3DMark", "blender": "Blender"}[metric.provider],
            suite_code=metric.suite_code, variant=metric.variant, metric_code=metric.metric_code,
            comparison_group_id=metric.comparison_group_id, source_url=None if metric.is_estimated else metric.source_url))
    primary = next((m for m in metrics if performance.primary and m.value_id == performance.primary.value_id), None)
    return PerformanceDisplay(product_id=performance.product_id, visible=bool(metrics), primary=primary, metrics=metrics)
