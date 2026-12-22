"""Validate a persisted, row-bound identity adjudication without rewriting raw facts."""
import hashlib
import json
import re

REVIEW_POLICY_VERSION = "performance-identity-20261031-v1"
PROXY_BATCH_PATH = "data/reports/nv7000-proxy-20261031"


def approved_proxy(review, row, product):
    return (review.get("decision") == "approved_proxy"
            and str(product["id"]) == "212deeb0-e3de-5bee-8e5b-d7f4cda9d811"
            and str(row.get("value_source_model_id")) == "27837"
            and row.get("match_match_scope") == "approved_storage_model_proxy"
            and review.get("reference_product_id") == "386eef86-3d49-5dcf-8610-5178a7a6953c"
            and review.get("relation_kind") == "user_approved_model_proxy"
            and review.get("checks", {}).get("model_reference_approved") is True)
REVIEWABLE_CAUTIONS = frozenset({
    "source_type_column_disagrees_with_local_ssd_do_not_reclassify",
    "raw_capacity_conflicts_with_explicit_title_capacity",
    "raw_storage_type_missing_not_rewritten",
    "no_full_cpu_model_equivalent_in_snapshot",
})


def review_digest(review):
    payload = {k: v for k, v in review.items() if k != "sha256"}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def review_binding(row, product):
    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    return {"product_id": str(product["id"]), "product_name": product.get("name"), "spec_revision": product.get("spec_revision"),
            "target_snapshot_sha256": digest(row.get("target_spec_snapshot") or {}),
            "configuration_sha256": digest(row.get("run_configuration") or {}),
            **{key: str(row.get(key)) if row.get(key) is not None else None for key in
               ("match_id", "match_target_id", "value_id", "value_source_model_id", "value_source_model_name",
                "metric_id", "run_id", "match_match_scope", "suite_provider")}}


def accepted_review(row, product):
    # Set only by the persistence adapter after immutable allowlist/evidence checks.
    if row.get("_identity_review_verified") is not True:
        return None
    evidence = row.get("match_match_evidence") or {}
    review = evidence.get("identity_review")
    if not isinstance(review, dict):
        return None
    if (review.get("policy_version") != REVIEW_POLICY_VERSION
            or review.get("decision") not in ("approved", "hidden", "approved_proxy")
            or review.get("binding") != review_binding(row, product)
            or review.get("sha256") != review_digest(review)):
        return None
    refs = review.get("evidence_refs")
    if not isinstance(refs, list) or not refs:
        return None
    if any(not isinstance(ref, dict) or not isinstance(ref.get("file"), str)
           or not ref["file"].startswith(("data/reports/performance-identity-20261031/", PROXY_BATCH_PATH + "/"))
           or ".." in ref["file"].replace("\\", "/").split("/")
           or not re.fullmatch(r"[0-9a-f]{64}", str(ref.get("sha256", ""))) for ref in refs):
        return None
    cleared = review.get("cleared_cautions")
    cautions = evidence.get("identity_cautions") or []
    if (not isinstance(cleared, list) or not all(isinstance(x, str) for x in cleared)
            or not set(cleared) <= REVIEWABLE_CAUTIONS.intersection(cautions)):
        return None
    checks = review.get("checks")
    if not isinstance(checks, dict):
        return None
    if review["decision"] == "approved" and not all(checks.get(k) is True for k in
            ("model_confirmed", "capacity_confirmed", "configuration_confirmed", "source_confirmed")):
        return None
    if review["decision"] == "approved_proxy" and (not approved_proxy(review, row, product)
            or not all(checks.get(k) is True for k in ("capacity_confirmed", "configuration_confirmed", "source_confirmed"))):
        return None
    return review


def cleared_identity_cautions(row, product):
    review = accepted_review(row, product)
    return set(review["cleared_cautions"]) if review and review["decision"] in ("approved", "approved_proxy") else set()
