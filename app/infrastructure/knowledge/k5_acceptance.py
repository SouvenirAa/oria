"""K5 release checks with bounded semantic review, separate from pool completeness.

Pure validation only: no model, database or file access. A passing structure check
does not establish that a citation supports a claim.
"""
from collections import Counter
import hashlib
import math


POLICY_VERSION = "k5-bounded-model-acceptance-v1"
STATUSES = {"answered", "conditional", "insufficient", "clarification"}


def select_answer_cases(cases, source_kinds=None):
    """Select 6 themes x 5 scenarios x 2 expressions, without ranking signals.

This is a bounded regression observation, not a newly independent blind test.
Source-format preference is fixed before calls and never depends on qrel count.
"""
    kinds = source_kinds or {}
    themes = ("product_identity", "compatibility_bios_qvl", "memory_storage",
              "power_installation", "troubleshooting_upgrade", "performance_software")
    outcomes = ("direct", "conditional", "identity_interference", "insufficient", "conflict_version")
    preferences = ("html", "table", "pdf", "json", "pdf")
    result = []
    for ti, theme in enumerate(themes):
        for oi, outcome in enumerate(outcomes):
            group = [c for c in cases if c["theme"] == theme and c["outcome"] == outcome]
            if not group:
                raise ValueError("missing_theme_outcome_stratum")
            wanted = preferences[(ti + oi) % len(preferences)]
            preferred = [c for c in group if kinds.get(c["intent_id"]) == wanted]
            selected = min(preferred or group, key=lambda c: hashlib.sha256(
                (POLICY_VERSION + "|" + c["intent_id"]).encode()).hexdigest())
            for language in ("en", "zh-Hans"):
                result.append({"query_id": selected["intent_id"] + ":" + language,
                    "intent_id": selected["intent_id"], "query": selected["queries"][language],
                    "language": language, "theme": theme, "outcome": outcome, "split": selected["split"],
                    "source_kind": kinds.get(selected["intent_id"], "unknown"),
                    "source_language": selected["source_language"],
                    "source_document_ids": selected.get("source_document_ids", []),
                    "source_unit_ids": selected.get("source_unit_ids", []),
                    "qrels": selected["qrels"], "conditions": selected.get("conditions", []),
                    "expected_answer": selected["expected_answer"],
                    "must_not_claim": selected.get("must_not_claim", []),
                    "reference_fields_for_reader_only": ["qrels", "expected_answer", "conditions", "must_not_claim"],
                    "selection_method": POLICY_VERSION + ":predeclared_source_format_then_ID_hash",
                    "new_blind_test": False})
    return result


def validate_answer_structure(answer, evidence, expected_language):
    """Check the answer envelope and frozen returned-evidence closure, not meaning.

`evidence` maps returned chunk IDs to current-generation evidence objects.
Missing/withdrawn/out-of-generation evidence cannot be cited just because an ID
appears elsewhere in the corpus.
"""
    errors, citations = [], []
    if not isinstance(answer, dict):
        return {"valid": False, "errors": ["answer_not_object"], "citations": [], "semantic_support": None}
    if answer.get("status") not in STATUSES:
        errors.append("invalid_answer_status")
    if answer.get("answer_language") != expected_language:
        errors.append("answer_language_mismatch")
    if not isinstance(answer.get("answer"), str) or not answer["answer"].strip():
        errors.append("missing_answer_text")
    claims = answer.get("claims")
    if not isinstance(claims, list):
        errors.append("claims_not_list")
        claims = []
    if answer.get("status") in {"answered", "conditional"} and not claims:
        errors.append("substantive_answer_has_no_claims")
    for number, claim in enumerate(claims):
        prefix = f"claim:{number}:"
        if not isinstance(claim, dict):
            errors.append(prefix + "not_object")
            continue
        if not isinstance(claim.get("text"), str) or not claim["text"].strip():
            errors.append(prefix + "missing_text")
        if type(claim.get("qualified")) is not bool:
            errors.append(prefix + "qualification_not_boolean")
        if not isinstance(claim.get("uncertainty"), str):
            errors.append(prefix + "uncertainty_not_text")
        ids = claim.get("evidence_chunk_ids")
        if not isinstance(ids, list) or any(not isinstance(cid, str) for cid in ids):
            errors.append(prefix + "invalid_evidence_ids")
            continue
        if len(ids) != len(set(ids)):
            errors.append(prefix + "duplicate_evidence_id")
        if answer.get("status") in {"answered", "conditional"} and not ids:
            errors.append(prefix + "substantive_claim_without_evidence")
        for cid in ids:
            if cid not in evidence:
                errors.append(prefix + "citation_outside_returned_evidence")
                continue
            source = evidence[cid]
            if not isinstance(source, dict):
                errors.append(prefix + "citation_source_not_object")
                continue
            if source.get("withdrawn") is True or source.get("current_generation_eligible") is False:
                errors.append(prefix + "citation_withdrawn_or_wrong_generation")
            if not all(source.get(key) for key in ("document_id", "document_version", "source_sha256", "source_regions")):
                errors.append(prefix + "citation_identity_or_locator_missing")
            regions = source.get("source_regions")
            if not isinstance(regions, list) or any(
                    not isinstance(region, dict) or not region.get("coordinate_space")
                    or not any(key in region for key in ("xpath", "json_pointer", "page_number", "page_index"))
                    for region in regions):
                errors.append(prefix + "citation_locator_not_resolvable")
            citations.append({"claim_index": number, "chunk_id": cid})
    return {"valid": not errors, "errors": errors, "citations": citations,
            "semantic_support": None, "original_locator_readback_passed": None,
            "scope": "structure_and_returned_identity_only"}


def summarize_semantic_reviews(rows):
    """Summarize explicit reader decisions. Null is never silently false/true.

Each row has answer_supported, hard_false_affirmation (bool or None),
citations_supported and locators_valid (lists of bool or None).
These decisions must come from actual answer/original review, not this function.
"""
    counts = Counter()
    ids = set()
    for row in rows:
        if not row.get("query_id") or row["query_id"] in ids:
            raise ValueError("unique_reviewed_query_id_required")
        ids.add(row["query_id"])
        counts["answers_total"] += 1
        for key, yes, no, unknown in (("answer_supported", "answers_supported", "answers_unsupported", "answers_unknown"),
                                      ("hard_false_affirmation", "hard_false_affirmations", "hard_false_negative_checks", "hard_false_unknown")):
            value = row.get(key)
            if value is None:
                counts[unknown] += 1
            elif type(value) is not bool:
                raise ValueError("semantic_review_requires_boolean_or_null")
            else:
                counts[yes if value else no] += 1
        for key, prefix in (("citations_supported", "citations"), ("locators_valid", "locators")):
            values = row.get(key)
            if not isinstance(values, list):
                raise ValueError("citation_and_locator_reviews_require_explicit_lists")
            counts[prefix + "_total"] += len(values)
            for value in values:
                if value is None:
                    counts[prefix + "_unknown"] += 1
                elif type(value) is not bool:
                    raise ValueError("semantic_review_requires_boolean_or_null")
                else:
                    counts[prefix + ("_supported" if value else "_unsupported")] += 1
        if len(row["citations_supported"]) != len(row["locators_valid"]):
            raise ValueError("each_reviewed_citation_requires_a_locator_decision")
    result = {key: counts[key] for key in (
        "answers_total", "answers_supported", "answers_unsupported", "answers_unknown",
        "hard_false_affirmations", "hard_false_negative_checks", "hard_false_unknown",
        "citations_total", "citations_supported", "citations_unsupported", "citations_unknown",
        "locators_total", "locators_supported", "locators_unsupported", "locators_unknown")}
    for name, prefix in (("answer_support_rate", "answers"), ("citation_semantic_rate", "citations"),
                         ("locator_success_rate", "locators")):
        reviewed = counts[prefix + "_supported"] + counts[prefix + "_unsupported"]
        result[name] = counts[prefix + "_supported"] / reviewed if reviewed else None
    result["scope"] = "explicit_reader_labels_not_automatic_semantic_judging"
    return result


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def assess_acceptance(report):
    """Evaluate declared release scope; never requires all pooled pairs reviewed.

Inputs: checks (explicit booleans), semantic (above), retrieval (ndcg10 and
relative_baseline_noninferior), language_directions, declared_directions.
Only explicitly declared directions gate adoption. Others stay unverified.
"""
    failures, pending = [], []
    for name in ("generation_identity", "hard_identity_permissions", "provider_contracts", "fallback_contracts",
                 "citation_structure", "original_locator_readback", "vectors_complete"):
        value = report.get("checks", {}).get(name)
        if value is None:
            pending.append("check:" + name)
        elif value is not True:
            failures.append("check:" + name)
    semantic = report.get("semantic", {})
    if semantic.get("answers_total", 0) < report.get("minimum_reviewed_answers", 60):
        pending.append("insufficient_answer_review_sample")
    for field in ("answers_unknown", "citations_unknown", "locators_unknown", "hard_false_unknown"):
        if semantic.get(field) is None or semantic[field] > 0:
            pending.append("semantic:" + field)
    for name, threshold in (("answer_support_rate", .95), ("citation_semantic_rate", .98), ("locator_success_rate", 1.0)):
        value = semantic.get(name)
        if not _finite(value):
            pending.append("semantic:" + name)
        elif not threshold <= value <= 1:
            failures.append("semantic:" + name)
    hard_false = semantic.get("hard_false_affirmations")
    if hard_false is None:
        pending.append("hard_false_affirmation_review_missing")
    elif hard_false != 0:
        failures.append("hard_false_affirmation")
    retrieval = report.get("retrieval", {})
    if not _finite(retrieval.get("ndcg10")):
        pending.append("retrieval_ndcg10_missing")
    elif not .80 <= retrieval["ndcg10"] <= 1:
        failures.append("retrieval_ndcg10_below_080")
    if retrieval.get("relative_baseline_noninferior") is not True:
        (pending if retrieval.get("relative_baseline_noninferior") is None else failures).append("retrieval_noninferiority")
    directions = report.get("language_directions", {})
    declared = report.get("declared_directions", [])
    if not declared:
        pending.append("release_language_scope_not_declared")
    direction_status = {}
    for name in set(directions) | set(declared):
        direction = directions.get(name, {})
        if direction.get("answerable_frozen_queries", 0) < 50:
            status = "insufficient_gold"
        elif direction.get("noninferior") is not True:
            status = "unverified" if direction.get("noninferior") is None else "failed"
        else:
            status = "verified_within_frozen_scope"
        direction_status[name] = status
        if name in declared and status != "verified_within_frozen_scope":
            (failures if status == "failed" else pending).append("language:" + name + ":" + status)
    return {"policy_version": POLICY_VERSION, "passed": not failures and not pending,
            "status": "failed" if failures else "incomplete" if pending else "passed_declared_scope",
            "failures": failures, "pending": pending, "language_directions": direction_status,
            "full_candidate_pool_review_required": False,
            "assessment_scope": report.get("assessment_scope", "bounded_regression_not_new_blind_confirmation")}
