"""Pure adopted-value projections. Never query, mutate, estimate, or call a model."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import PurePosixPath
import re

from app.domain.read_contracts import ProductBundle, ReadError, PERFORMANCE_POLICY_VERSION
from app.domain.read_projections import ImageRead, MediaRead, MetricRead, PerformanceRead, PriceRead
from app.application.services.performance_reviews import accepted_review, cleared_identity_cautions
from app.domain.price_evidence import PRICE_EVIDENCE_POLICY_VERSION, source_amount_conflicts, price_anchor_references

SAFE_INTEGER = 9007199254740991
PRICE_ORDER = ("observed_reference", "similar_spec_estimate", "simulated_spec_price")
MEDIA_LAYERS = {"matched_zol_product", "comparable_same_brand", "category_brand_shared", "category_generic"}
EXACT_SCOPES = {"exact_cpu_model", "exact_cpu_model_source_statistics", "full_CPU_model_raw_alias",
                "brand_model_capacity", "complete_mpn_capacity", "complete_mpn_capacity_extension",
                "device_code_capacity", "tested_drive_model_capacity_source_statistics", "explicit_vram",
                "gpu_chip_explicit_memory"}
CHIP_SCOPES = {"chip_only", "gpu_chip_only", "chip_family_variant_unconfirmed",
               "gpu_chip_family_reference", "gpu_chip_reference_statistics_configuration_qualifications_retained"}
# M1 2026-10-30: these source-reviewed notices limit a claim to reference use;
# they are not a new exact SKU/VRAM assertion. Other/new cautions fail closed.
REFERENCE_NOTICE_CAUTIONS = frozenset({
    "multiple_raw_MPN_values_preserved_not_merged",
    "raw_secondary_MPNs_not_in_primary_metadata",
    "source_chip_score_does_not_confirm_memory_type",
    "source_chip_score_does_not_confirm_vram_capacity",
    "same_chip_family_reference_only_LHR_GHz_or_liquid_variant_unconfirmed",
})
BLOCKING_IDENTITY_CAUTIONS = frozenset({
    "source_type_column_disagrees_with_local_ssd_do_not_reclassify",
    "raw_capacity_conflicts_with_explicit_title_capacity",
    "raw_storage_type_missing_not_rewritten",
    "no_full_cpu_model_equivalent_in_snapshot",
})
IDENTITY_CAUTION_POLICY_VERSION = PERFORMANCE_POLICY_VERSION


def inconsistent(reason, **details):
    raise ReadError("DATA_INCONSISTENCY", "Published adopted value is inconsistent with its details", reason=reason, **details)


def _same(a, b):
    return a is None and b is None or a is not None and b is not None and str(a) == str(b)


def _active(bundle, *, historical_read=False):
    if bundle.product.get("status") != "catalogued" and not historical_read:
        raise ReadError("PRODUCT_INACTIVE", "Product is not currently catalogued")


def _money(value):
    if type(value) is not int or not 0 < value <= SAFE_INTEGER:
        inconsistent("invalid_minor_units")
    return value


def _aware(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            inconsistent("invalid_source_timestamp")
    if not isinstance(value, datetime) or value.tzinfo is None:
        inconsistent("timezone_required")
    return value


def _quantity(bundle, evidence):
    specs = bundle.specs or {}
    field = {"RAM": "module_count", "CaseFan": "pack_count"}.get(bundle.product["category"])
    if field and type(specs.get(field)) is int and specs[field] > 0:
        return specs[field], "catalog_" + field + "_price_not_reconverted"
    source = evidence.get("source_record", {})
    if type(source.get("target_local_sales_quantity")) in (int, float):
        quantity = source["target_local_sales_quantity"]
        if quantity > 0 and int(quantity) == quantity:
            return int(quantity), "source_target_local_sales_quantity_price_not_reconverted"
    return None, "unknown_no_conversion_performed"


def _reference(bundle):
    product = bundle.product
    candidates = {
        "observed_reference": bundle.reference_prices,
        "similar_spec_estimate": [r for r in bundle.price_estimates if r["estimate_kind"] == "similar_spec_estimate"],
        "simulated_spec_price": [r for r in bundle.price_estimates if r["estimate_kind"] == "simulated_spec_price"],
    }
    selected_kind = next((k for k in PRICE_ORDER if candidates[k]), None)
    cached = product.get("default_price_minor")
    if selected_kind is None:
        if cached is not None or product.get("default_price_kind") is not None:
            inconsistent("price_cache_without_detail")
        return PriceRead(product_id=product["id"], status="needs_verification", pricing_mode="reference",
                         limitations=["reference_price_unavailable"])
    if len(candidates[selected_kind]) != 1:
        inconsistent("ambiguous_price_adoption", price_kind=selected_kind)
    selected = candidates[selected_kind][0]
    if not _same(selected["product_id"], product["id"]):
        inconsistent("price_product_identity")
    amount = _money(selected["reference_price_minor"] if selected_kind == "observed_reference" else selected["amount_minor"])
    if (type(cached) is not int or cached != amount or product.get("default_price_kind") != selected_kind
            or product.get("default_price_currency") != selected["currency"]):
        inconsistent("default_price_cache_mismatch")
    if selected["currency"] != "CNY":
        inconsistent("unsupported_adopted_currency")
    # Validate the originally adopted cache before a qualification fallback;
    # rejecting bad evidence must not hide an unrelated cache/data corruption.
    rejected=[]
    for kind in PRICE_ORDER:
        rows=candidates[kind]
        if not rows:continue
        if len(rows)!=1:inconsistent('ambiguous_price_adoption',price_kind=kind)
        row=rows[0]
        if not _same(row['product_id'],product['id']):inconsistent('price_product_identity')
        conflicts=source_amount_conflicts(row.get('evidence',{}))
        for anchor in price_anchor_references(row.get('evidence',{})):
            for anchor_id in anchor['product_ids']:
                matches=[r for r in bundle.price_reference_anchors if _same(r['product_id'],anchor_id)
                    and (not anchor['source_urls'] or r.get('source_url') in anchor['source_urls'])
                    and (anchor['reference_price_minor'] is None or _same(r.get('reference_price_minor'),anchor['reference_price_minor']))
                    and (anchor['record_id'] is None or _same(r.get('id'),anchor['record_id']))]
                if len(matches)!=1:
                    conflicts.append({'reason':'estimate_anchor_reference_unavailable' if not matches else 'estimate_anchor_reference_ambiguous',
                        'anchor_product_id':str(anchor_id)})
                else:
                    conflicts += [dict(v,anchor_product_id=str(anchor_id)) for v in source_amount_conflicts(matches[0].get('evidence',{}))]
        if conflicts:
            rejected.append({'record_id':str(row['id']),'price_kind':kind,'conflicts':conflicts});continue
        selected_kind,selected=kind,row
        amount=_money(row['reference_price_minor'] if kind=='observed_reference' else row['amount_minor'])
        if row['currency']!='CNY':inconsistent('unsupported_adopted_currency')
        break
    else:
        return PriceRead(product_id=product['id'],status='needs_verification',pricing_mode='reference',
            limitations=['reference_price_unavailable','source_amount_integrity_rejected'],
            evidence={'qualification_policy':PRICE_EVIDENCE_POLICY_VERSION,'rejected':rejected})
    evidence = selected.get("evidence", {})
    count, basis = _quantity(bundle, evidence)
    return PriceRead(product_id=product["id"], status="reference_only", pricing_mode="reference",
        amount_minor=amount, currency=selected["currency"], price_kind=selected_kind,
        selected_record_id=selected["id"], is_estimated=selected_kind != "observed_reference",
        confidence=selected.get("confidence"), physical_units_per_package=count, quantity_basis=basis,
        captured_at=_aware(selected.get("captured_at")), record_created_at=_aware(selected.get("created_at")),
        source=selected.get("source") or selected.get("method_version"), source_url=selected.get("source_url"),
        evidence=evidence if not rejected else dict(evidence,qualification_policy=PRICE_EVIDENCE_POLICY_VERSION,rejected=rejected),
        limitations=["not_verified_current_purchase_price", "price_already_normalized_no_quantity_conversion"]+
            (["source_amount_integrity_fallback"] if rejected else []))


def project_price(bundle: ProductBundle, *, pricing_mode="reference", now=None, historical_read=False) -> PriceRead:
    _active(bundle, historical_read=historical_read)
    if pricing_mode not in ("reference", "current_purchase"):
        raise ReadError("INVALID_ARGUMENT", "Unsupported pricing mode")
    reference = _reference(bundle)  # Even purchase mode must not hide a broken default cache.
    if pricing_mode == "reference":
        return reference
    now = _aware(now or datetime.now(timezone.utc))
    offers = {str(r["id"]): r for r in bundle.offers if _same(r.get("product_id"), bundle.product["id"])
              and r.get("match_status") == "verified" and r.get("status") == "active"}
    valid = []
    for observation in bundle.observations:
        offer = offers.get(str(observation.get("offer_id")))
        if offer is None:
            continue
        timestamp = _aware(observation.get("observed_at"))
        amount = observation.get("current_price_minor")
        if (timestamp is None or not now - timedelta(hours=24) <= timestamp <= now
                or observation.get("in_stock") is not True or observation.get("currency") != "CNY"
                or observation.get("promotion_conditions") or type(amount) is not int or amount <= 0):
            continue
        # An offer must explicitly identify the sale unit; a verified name alone
        # cannot silently inherit the reference package qualification.
        if not offer.get("matching_evidence", {}).get("sales_package_verified"):
            continue
        valid.append((timestamp, str(observation["id"]), offer, observation))
    if not valid:
        return PriceRead(product_id=bundle.product["id"], status="needs_verification", pricing_mode=pricing_mode,
            limitations=["fresh_verified_in_stock_offer_with_verified_sales_package_required"])
    _, _, offer, row = max(valid, key=lambda x: (x[0], x[1]))
    quantity, basis = _quantity(bundle, {})
    return PriceRead(product_id=bundle.product["id"], status="eligible", pricing_mode=pricing_mode,
        amount_minor=_money(row["current_price_minor"]), currency="CNY", price_kind="observed_current_offer",
        selected_record_id=row["id"], source=offer.get("platform"), source_url=row.get("source_url") or offer.get("url"),
        captured_at=_aware(row["observed_at"]), physical_units_per_package=quantity, quantity_basis=basis,
        evidence={"offer_id": str(offer["id"]), "observation_id": str(row["id"]),
                  "matching_evidence": offer.get("matching_evidence", {}), "promotion_conditions": {}},
        limitations=["availability_and_price_only_at_observed_time", "no_shipping_or_service_cost_inference"])


def project_media(bundle: ProductBundle, *, historical_read=False) -> MediaRead:
    _active(bundle, historical_read=historical_read)
    product, rows = bundle.product, sorted(bundle.images, key=lambda r: r["sort_order"])
    if not rows:
        if product.get("main_image_asset_id") is not None:
            inconsistent("main_image_cache_without_details")
        return MediaRead(product_id=product["id"], status="needs_verification", limitations=["display_images_unavailable"])
    if (len(rows) > 8 or [r["sort_order"] for r in rows] != list(range(1, len(rows)+1))
            or [r["role"] for r in rows] != ["main"] + ["detail"]*(len(rows)-1)
            or len({str(r["asset_id"]) for r in rows}) != len(rows)
            or not _same(product.get("main_image_asset_id"), rows[0]["asset_id"])):
        inconsistent("invalid_main_detail_order_or_cache")
    images = []
    for row in rows:
        key = row.get("asset_file_key", "")
        path = PurePosixPath(key)
        if (not _same(row["product_id"], product["id"]) or row["image_layer"] not in MEDIA_LAYERS
                or not key.startswith("data/media/") or "\\" in key or path.is_absolute()
                or any(x in (".", "..") for x in key.split("/"))
                or not re.fullmatch("[0-9a-f]{64}", row.get("asset_sha256", ""))
                or not row.get("asset_mime_type", "").startswith("image/")
                or any(type(row.get("asset_"+x)) is not int or row["asset_"+x] <= 0
                       for x in ("width", "height", "byte_size"))):
            inconsistent("invalid_media_asset_identity_or_metadata")
        images.append(ImageRead(association_id=row["id"], asset_id=row["asset_id"], role=row["role"],
            sort_order=row["sort_order"], file_key=key, sha256=row["asset_sha256"], mime_type=row["asset_mime_type"],
            width=row["asset_width"], height=row["asset_height"], byte_size=row["asset_byte_size"],
            image_layer=row["image_layer"], borrowed=row["image_layer"] != "matched_zol_product",
            reference_product_id=row.get("reference_product_id"), source_metadata=row.get("source_metadata", {})))
    return MediaRead(product_id=product["id"], status="eligible", main_asset_id=product["main_image_asset_id"],
                     images=images, limitations=["display_identity_not_specification_or_compatibility_evidence"])


def _number(value):
    if isinstance(value, bool):
        inconsistent("boolean_benchmark_score")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        inconsistent("invalid_benchmark_number")
    if not number.is_finite():
        inconsistent("nonfinite_benchmark_number")
    return number


def _metric(row, bundle):
    metadata = row.get("value_calculation_metadata") or {}
    estimated = row["value_value_kind"] == "estimated"
    provider, scope = row["suite_provider"], row["match_match_scope"]
    selected = row.get("selection_id") is not None
    target_id = row.get("selection_target_id") if selected else row.get("match_target_id")
    role = row.get("selection_usage_role") if selected else "display"
    limitations = []
    refs = [r for r in bundle.benchmark_references if _same(r.get("reference_derived_value_id"), row["value_id"])]
    formal_v2 = (row.get("run_ingest_key", "").startswith("passmark:adopted-v2-estimate:")
                 and row.get("run_configuration", {}).get("source") == "adopted_v2_not_v3_experimental"
                 and row.get("value_calibration_version") == "family-separated-oof-confidence-v2")
    positive = (row.get("value_value") is not None and _number(row["value_value"]) > 0)
    confirmed = row.get("match_match_status") == "confirmed"
    value_valid = row.get("value_value_status") == "valid" and row.get("value_validation_status") == "passed" and positive
    run_valid = row.get("run_validity_status") == "valid"
    category_scopes = {
        "CPU": {"exact_cpu_model", "exact_cpu_model_source_statistics", "full_CPU_model_raw_alias"},
        "GPU": CHIP_SCOPES | {"explicit_vram", "gpu_chip_explicit_memory"},
        "Storage": {"brand_model_capacity", "complete_mpn_capacity", "complete_mpn_capacity_extension",
                    "device_code_capacity", "tested_drive_model_capacity_source_statistics", "approved_storage_model_proxy"},
    }
    known_scope = scope in category_scopes.get(bundle.product["category"], set()) | {"local_spec_estimate"}
    aligned = (_same(target_id, bundle.product.get("benchmark_target_id"))
               and (not selected or _same(row.get("match_target_id"), target_id))
               and (not selected or _same(row.get("selection_target_match_id"), row.get("match_id")))
               and _same(row.get("match_value_id"), row.get("value_id"))
               and (not selected or _same(row.get("selection_metric_id"), row.get("value_metric_id")))
               and _same(row.get("match_metric_id"), row.get("value_metric_id"))
               and _same(row.get("value_metric_id"), row.get("metric_id"))
               and _same(row.get("value_run_id"), row.get("run_id"))
               and _same(row.get("run_suite_id"), row.get("suite_id"))
               and _same(row.get("metric_suite_id"), row.get("suite_id")))
    if not aligned:
        inconsistent("benchmark_relation_chain_mismatch")
    if row.get("target_category") != bundle.product["category"] or row.get("metric_subject_category") != bundle.product["category"]:
        inconsistent("benchmark_subject_category_mismatch")
    identity_evidence = row.get("match_match_evidence") or {}
    cautions = identity_evidence.get("identity_cautions") or []
    review = accepted_review(row, bundle.product)
    blocking_cautions = set(cautions) - REFERENCE_NOTICE_CAUTIONS - cleared_identity_cautions(row, bundle.product)
    if review and review["decision"] == "hidden":
        blocking_cautions.add("reviewed_identity_not_adopted")
    if scope == "approved_storage_model_proxy":
        limitations.append("user_approved_model_proxy_not_target_model_measurement")
        if not review or review["decision"] != "approved_proxy":
            blocking_cautions.add("proxy_requires_bound_user_approval")
    configuration = row.get("run_configuration") or {}
    count_key = {"CPU": "cpu_count", "GPU": "gpu_count", "Storage": "storage_device_count"}.get(bundle.product["category"])
    multiple_devices = any(type(configuration.get(k)) is int and configuration[k] > 1
                           for k in (count_key, "device_count"))
    counts = [configuration[k] for k in (count_key, "device_count") if type(configuration.get(k)) is int]
    single_status = "multiple_devices" if multiple_devices else "single_confirmed" if counts and all(n == 1 for n in counts) else "unknown"
    if scope in CHIP_SCOPES:
        limitations.append("chip_reference_not_exact_retail_sku_or_vram_claim")
    limitations.extend(cautions)
    if not confirmed or not known_scope or blocking_cautions or multiple_devices:
        limitations.append("identity_requires_verification")
    if multiple_devices:
        limitations.append("multi_device_result_not_single_component_performance")
    if not value_valid or not run_valid:
        limitations.append("source_value_or_run_not_valid")
    if estimated:
        limitations.extend(["estimate_not_measurement", "estimate_cannot_prove_hard_performance_threshold"])
        if not formal_v2:
            limitations.append("not_formal_v2_estimate")
        if row.get("value_confidence") == "very_low":
            limitations.append("very_low_confidence_excluded_from_recommendation")
        if not refs:
            limitations.append("estimate_reference_provenance_missing")
        if any(r.get("anchor_value_kind") == "estimated" for r in refs):
            limitations.append("estimate_anchor_is_estimated")
    if provider != "passmark":
        limitations.append("display_only_not_recommendation_input")
    if not selected:
        limitations.append("unselected_source_metric_display_only")
    if row.get("run_benchmark_version") is None:
        limitations.append("benchmark_version_unspecified_not_universally_comparable")
    basis = {k: row.get("run_"+k) for k in ("comparison_group", "benchmark_version", "software_version",
             "render_backend", "scene_name", "scene_checksum", "blender_build_hash", "benchmark_script_version",
             "benchmark_script_checksum", "benchmark_launcher_version", "benchmark_launcher_checksum", "configuration")}
    basis.update(provider=provider, suite_code=row["suite_suite_code"], variant=row["suite_variant"],
                 metric_code=row["metric_metric_code"], unit=row.get("metric_unit"),
                 subject_category=row["metric_subject_category"])
    if review and review.get("source_identity_scope") == "retail_AIC_model_capacity_internal_RAID0":
        basis["device_configuration_scope"] = "retail_accelerator_card_internal_raid0"
    identity_basis = {k: v for k, v in basis.items() if k != "configuration"}
    identity_basis["workload_configuration"] = {k: configuration[k] for k in
        ("cpu_count", "gpu_count", "device_count", "threads", "backend") if configuration.get(k) is not None}
    comparison = hashlib.sha256(json.dumps(identity_basis, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()
    eligible = (selected and provider == "passmark" and confirmed and known_scope and not blocking_cautions and not multiple_devices and value_valid and run_valid
                and row.get("selection_recommendation_enabled") is True
                and (not estimated or formal_v2 and row.get("value_confidence") in ("medium", "low")
                     and refs and not any(r.get("anchor_value_kind") == "estimated" for r in refs)))
    return MetricRead(value_id=row["value_id"], selection_id=row.get("selection_id"), is_current_selection=selected,
        target_id=target_id, metric_id=row["metric_id"],
        run_id=row["run_id"], suite_id=row["suite_id"], provider=provider, suite_code=row["suite_suite_code"],
        variant=row["suite_variant"], metric_code=row["metric_metric_code"], unit=row.get("metric_unit"),
        direction=row["metric_direction"], value=_number(row["value_value"]) if row.get("value_value") is not None else None,
        value_status=row["value_value_status"], value_kind=row["value_value_kind"], usage_role=role,
        identity_scope=scope, identity_status=("needs_verification" if not confirmed or blocking_cautions or multiple_devices or not known_scope
            else "confirmed_reference" if scope in CHIP_SCOPES or cautions or estimated else "confirmed"),
        identity_cautions=cautions, identity_evidence=identity_evidence,
        single_device_status=single_status,
        comparison_group_id=comparison, comparison_basis=basis, is_estimated=estimated,
        confidence=row.get("value_confidence"), estimator_version=row.get("value_estimator_version"),
        calibration_version=row.get("value_calibration_version"), uncertainty_lower=row.get("value_uncertainty_lower"),
        uncertainty_upper=row.get("value_uncertainty_upper"), uncertainty_kind=metadata.get("uncertainty", {}).get("kind"),
        sample_count=row.get("value_sample_count"), recommendation_eligible=bool(eligible),
        hard_threshold_evidence=bool(eligible and not estimated and not cautions and scope in EXACT_SCOPES), limitations=limitations,
        source_url=row.get("run_source_url"), retrieved_at=row.get("run_retrieved_at"),
        evidence_refs=row.get("run_evidence_refs") or {}, references=refs, calculation_metadata=metadata)


def project_performance(bundle: ProductBundle, *, historical_read=False) -> PerformanceRead:
    _active(bundle, historical_read=historical_read)
    product = bundle.product
    candidate_rows = [r for r in bundle.performance if r.get("selection_is_current") is not False]
    unconfirmed = [r for r in candidate_rows if r.get("match_match_status") != "confirmed"]
    if any(_same(r.get("value_id"), product.get("default_benchmark_value_id")) for r in unconfirmed):
        inconsistent("default_benchmark_identity_unconfirmed")
    rows = [r for r in candidate_rows if r.get("match_match_status") == "confirmed"]
    metrics = [_metric(row, bundle) for row in rows]
    primary = [m for m in metrics if m.usage_role == "recommendation_primary"]
    if len(primary) > 1:
        inconsistent("multiple_current_primary_benchmarks")
    selected = primary[0] if primary else None
    if selected is not None and selected.provider != "passmark":
        inconsistent("non_passmark_primary")
    fields = ("default_benchmark_value_id", "default_benchmark_score", "default_benchmark_kind", "default_benchmark_confidence")
    if selected is None:
        if any(product.get(k) is not None for k in fields) or product.get("default_benchmark_eligible"):
            inconsistent("benchmark_cache_without_current_primary")
    else:
        if (not _same(product.get("default_benchmark_value_id"), selected.value_id)
                or product.get("default_benchmark_score") is None
                or _number(product["default_benchmark_score"]) != selected.value
                or product.get("default_benchmark_kind") != selected.value_kind
                or product.get("default_benchmark_confidence") != selected.confidence):
            inconsistent("default_benchmark_cache_mismatch")
        selection = next(r for r in rows if r["selection_usage_role"] == "recommendation_primary")
        if product.get("default_benchmark_eligible") is not selection.get("selection_recommendation_enabled"):
            inconsistent("default_benchmark_eligibility_cache_mismatch")
    eligible = selected is not None and selected.recommendation_eligible
    limitations = ["read_projection_not_a_published_workload_utility_or_fps_prediction"]
    if unconfirmed:
        limitations.append("unconfirmed_source_matches_not_adopted_as_product_metrics")
    if selected is None:
        limitations.append("no_benchmark_by_design" if product["category"] not in ("CPU", "GPU", "Storage") else "primary_benchmark_unavailable")
    elif not eligible:
        limitations.append("primary_not_qualified_for_reference_recommendation")
    applicable = product["category"] in ("CPU", "GPU", "Storage")
    return PerformanceRead(product_id=product["id"], status="reference_only" if eligible or not applicable else "needs_verification",
        policy_version=PERFORMANCE_POLICY_VERSION,
        metric_applicability="applicable" if applicable else "not_applicable",
        target_id=product.get("benchmark_target_id"), primary=selected, metrics=metrics,
        recommendation_eligible=bool(eligible), limitations=limitations)
