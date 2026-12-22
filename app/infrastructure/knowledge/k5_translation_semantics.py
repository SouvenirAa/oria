"""Narrow semantic safeguards and derived approvals; raw translations stay intact."""
import re


GUARD_VERSION = "k5-known-restriction-and-applicability-ambiguity:v2"
_DOCUMENT_ONLY_APPLICATION = re.compile(
    r"\b(?:(?:this|the)\s+)?(?:document(?:ation)?|material|source)\s+"
    r"(?:(?:is|would|will|can|may)\s+)?only\s+"
    r"(?:(?:is|be|can\s+be|may\s+be)\s+)?(?:appl(?:ies|y|icable)|suitable)\b", re.I)
_APPLICABILITY_OBJECT_AMBIGUITY = re.compile(
    r"\bwhether\s+determin(?:e|ing)\s+what\s+is\s+applicable\b", re.I)


def semantic_pivot_guard(package, pivot):
    """Catch one observed Japanese restriction drift, not general equivalence."""
    result = {"accepted": True, "reason": None, "guard_version": GUARD_VERSION,
              "scope": "observed_japanese_restriction_drift_and_chinese_applicability_object_ambiguity_only",
              "semantic_equivalence_certified": False}
    if not isinstance(pivot, str) or not pivot.strip():
        return {**result, "accepted": False, "reason": "no_nonempty_pivot"}
    if (package.get("source_language") == "ja"
            and "この資料だけで" in package.get("query", "")
            and _DOCUMENT_ONLY_APPLICATION.search(pivot)):
        return {**result, "accepted": False,
                "reason": "japanese_document_only_evidence_scope_changed_to_exclusive_applicability"}
    if (package.get("source_language") == "zh-Hans"
            and "能否确定适用于我的机器" in package.get("query", "")
            and _APPLICABILITY_OBJECT_AMBIGUITY.search(pivot)):
        return {**result, "accepted": False,
                "reason": "chinese_applicability_yesno_became_ambiguous_what_selection"}
    return result


def build_semantic_approval_overlay(rows, reviewed_rows=()):
    """Append no approvals to raw records; return a separately publishable overlay.

    A scoped guard pass is never advertised as a complete semantic review. Manual
    assistant review rejects/uncertainties are bound to the exact request identity.
    """
    reviews = {(r["query_id"], r["request_identity_sha256"]): r for r in reviewed_rows}
    derived = []
    for row in rows:
        parsed = row.get("result") or {}
        structural = parsed.get("accepted") is True
        guard = semantic_pivot_guard(row["package"], parsed.get("pivot")) if structural else None
        review = reviews.get((row["query_id"], row["request_identity_sha256"]))
        reviewed_allowed = review is None or review.get("use_pivot_approved_by_this_review") is True
        approved = structural and guard["accepted"] and reviewed_allowed
        derived.append({
            "query_id": row["query_id"], "source_language": row["source_language"],
            "request_identity_sha256": row["request_identity_sha256"],
            "package_sha256": row["package"]["package_sha256"],
            "structural_accepted": structural, "semantic_guard": guard,
            "individual_review_status": review.get("semantic_status") if review else None,
            "pivot_approved_for_retrieval": approved,
            "pivot": parsed.get("pivot") if approved else None,
            "original_query": row["package"]["query"],
            "fallback_reason": (None if approved else
                ("individual_semantic_review_rejected_or_uncertain" if not reviewed_allowed else
                 ((guard or {}).get("reason") or parsed.get("reason") or row.get("error")))),
            "approval_scope": "structural_plus_known_error_guard_and_available_individual_review",
            "full_semantic_equivalence_certified": False,
        })
    return derived
