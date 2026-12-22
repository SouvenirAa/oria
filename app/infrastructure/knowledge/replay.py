"""K1 structured evidence replay, deliberately not a semantic QA model."""

from __future__ import annotations

import copy
import re
from pathlib import Path

from .citations import resolve_citation
from .contracts import normalized_identity
from .pipeline import _scope_matches


def _search_key(text: str) -> str:
    # Search normalization is not product identity normalization.
    return re.sub(r"[\s\u200b\u00ad]+", "", normalized_identity(text))


def _literal_in(text: str, keyword: str) -> bool:
    normalized = normalized_identity(text.replace("™", " ").replace("®", " ")).replace("\u200b", "").replace("\u00ad", "")
    key = normalized_identity(keyword)
    pattern = re.escape(key).replace(r"\ ", r"\s*")
    if key and key[0].isascii() and key[0].isalnum():
        pattern = r"(?<![a-z0-9])" + pattern
    if key and key[-1].isascii() and key[-1].isalnum():
        pattern += r"(?![a-z0-9])"
    return bool(key) and re.search(pattern, normalized) is not None


def _evidence_projection(chunk: dict, keywords: list[str], selectors: dict | None = None) -> list[dict]:
    """Select source-backed units; unresolved page context cannot add matches."""
    if chunk.get("chunk_type") == "table_rows":
        primary = chunk.get("primary_text") or chunk["content"].split("[Page context; applicability to this row unverified]", 1)[0]
        fields = chunk.get("source_fields", {})
        requested_fields = (selectors or {}).get("projection_fields", [])
        if fields:
            requested_fields = [name for name in requested_fields if name in fields]
            row_keys = (selectors or {}).get("row_key", {})
            row_key_fields = {name.removesuffix("_query") for name in row_keys}
            selected_fields = {name: value for name, value in fields.items()
                               if (not requested_fields or name in requested_fields or name in row_key_fields)
                               and (not re.search(r"sha[-_]?256|md5|checksum", name, re.I)
                                    or name in requested_fields
                                    or any(re.search(r"sha[-_]?256|md5|checksum", k, re.I) for k in keywords))}
            # Keep source-record identity while omitting unrelated file-integrity
            # metadata from the quoted claim. The original row remains archived.
            primary = "\n".join(name + ": " + str(value) for name, value in selected_fields.items())
        notes = chunk.get("source_condition_texts", [])
        text = "\n".join([primary, *notes])
        if not all(_literal_in(text, k) for k in keywords):
            return []
        exact_label = any(re.search(r"(?im)^\s*" + re.escape(k) + r"\s*\|", primary) for k in keywords)
        return [{"text": text.strip(), "source_regions": chunk["source_regions"],
                 "unit_ids": [], "priority": 4 if exact_label else 3,
                 "projection_kind": "complete_table_rows_and_applicable_notes"}]
    units = chunk.get("source_units", [])
    matches = []
    for index, unit in enumerate(units):
        if all(_literal_in(unit["text"], k) for k in keywords):
            matches.append({"text": unit["text"], "source_regions": unit["source_regions"],
                            "unit_ids": [unit["unit_id"]], "priority": 2,
                            "source_order": index, "projection_kind": "complete_source_unit"})
    if matches:
        return matches
    starts = [i for i, unit in enumerate(units) if re.match(r"^\d+[.、]\s", unit["text"])]
    for position, start in enumerate(starts):
        stop = starts[position + 1] if position + 1 < len(starts) else len(units)
        step = units[start:stop]
        if all(_literal_in("\n".join(u["text"] for u in step), k) for k in keywords):
            # Alternative methods often live under one numbered step. Keep its
            # introduction and immediately preceding step as source context,
            # rather than quote unrelated later installation/troubleshooting.
            preceding = starts[position - 1] if position else start
            selected = units[:starts[0]] + units[preceding:stop]
            return [{"text": "\n".join(u["text"] for u in selected),
                     "source_regions": [r for u in selected for r in u["source_regions"]],
                     "unit_ids": [u["unit_id"] for u in selected], "priority": 1,
                     "projection_kind": "complete_outline_step_with_source_context"}]
    text = chunk["content"].split("[Page context; applicability to this row unverified]", 1)[0]
    if all(_literal_in(text, k) for k in keywords):
        # Multiple requested concepts may span sentences or alternative steps.
        # Preserve the entire parent rather than discard a missing dependency.
        return [{"text": text, "source_regions": chunk["source_regions"], "unit_ids": [],
                 "priority": 1, "projection_kind": "whole_parent_multi_unit_fallback"}]
    return []


def replay_evidence(root: Path, request: dict, results: list[dict], *, authorized: bool = True) -> dict:
    request = copy.deepcopy(request)
    selectors = request.get("selectors", {})
    if selectors.get("keywords") is not None:
        request["keywords"] = selectors["keywords"]
    selected = [r for r in results if not request.get("sample_ids") or r["document"]["sample_id"] in request["sample_ids"]]
    base = {"mode": "k1_structured_evidence_replay", "facts_approved": False, "confirmed_compatibility": False, "online_eligible": False, "citations": [], "evidence_text": "", "conditions": []}
    if not request.get("sample_ids") and not request.get("model"):
        return {**base, "status": "insufficient", "reason": "explicit_source_or_subject_required"}
    if not selected:
        return {**base, "status": "insufficient", "reason": "source_scope_unavailable"}
    if not authorized:
        return {**base, "status": "conflict", "reason": "unauthorized"}
    if any(r["document"].get("unresolved_conflict") for r in selected):
        return {**base, "status": "conflict", "reason": "unresolved_source_conflict"}
    qualified, rejected = [], []
    for result in selected:
        ok, why = _scope_matches(result["document"], request)
        if ok:
            qualified.append(result)
        else:
            rejected.append(why)
    if not qualified:
        if "wrong_revision" in rejected:
            return {**base, "status": "conflict", "reason": "wrong_revision"}
        status = "insufficient" if set(rejected) <= {"pcb_revision_unknown", "exact_model_scope_unknown"} else "identity_mismatch"
        return {**base, "status": status, "reason": ",".join(sorted(set(rejected)))}
    if request.get("conditions", {}).get("pcb_revision_required") and any(r["document"].get("scope", {}).get("pcb_revision") is None for r in qualified):
        return {**base, "status": "insufficient", "reason": "pcb_revision_unknown"}
    scope_conditions = request.get("admissibility", {}).get("scope", {})
    for result in qualified:
        source_context = result["document"].get("source_context", {})
        for key in ("cpu_series", "response_page"):
            if key not in scope_conditions:
                continue
            if source_context.get(key) is None:
                return {**base, "status": "insufficient", "reason": "source_scope_context_unknown", "scope_field": key}
            actual, requested = str(source_context[key]), str(scope_conditions[key])
            # Manufacturer dropdown-group orthography is not SKU matching.
            simplify = lambda s: re.sub(r"[\W_®™]+", "", normalized_identity(s))
            if simplify(actual) != simplify(requested):
                return {**base, "status": "identity_mismatch", "reason": "source_scope_context_mismatch", "scope_field": key}
    keywords = [k for k in request.get("keywords", []) if k]
    if not keywords:
        return {**base, "status": "insufficient", "reason": "structured_evidence_selector_required"}
    candidates = []
    for result in qualified:
        document = result["document"]
        if document["parse_status"] not in {"usable", "partial"}:
            continue
        for chunk in result["chunks"]:
            if not chunk.get("k1_usable", False):
                continue
            for projection in _evidence_projection(chunk, keywords, selectors):
                candidates.append((projection["priority"], chunk.get("chunk_index", 0),
                                   projection.get("source_order", 0), chunk, document, projection))
    if not candidates:
        return {**base, "status": "insufficient", "reason": "no_support_in_selected_source_regions"}
    candidates.sort(key=lambda t: (-t[0], t[1], t[2], t[3]["chunk_id"]))
    citations, contents, conditions, rejected_citations = [], [], [], []
    projections = []
    # K1 source-statement replay selects the first most direct complete evidence
    # unit. It does not turn eight broad keyword matches into one implied claim.
    for _, _, _, chunk, document, projection in candidates[:1]:
        resolved = resolve_citation(root, chunk, document)
        if resolved["status"] != "located":
            rejected_citations.append(resolved)
            continue
        selected_ids = set(projection["unit_ids"])
        known_ids = {u["unit_id"] for u in chunk.get("source_units", [])}
        if not selected_ids <= known_ids:
            rejected_citations.append({"status": "rejected", "reason": "unknown_source_unit"})
            continue
        if request.get("predicate", "source_statement") not in {"source_statement", "evidence_admissibility"} and chunk.get("source_units"):
            # A domain conclusion is not implemented here. Its related evidence
            # must retain the complete verified parent, including adjacent
            # prerequisites/assumptions, rather than a narrow matching sentence.
            projection = {**projection, "text": chunk["content"].split("[Page context; applicability to this row unverified]", 1)[0],
                          "unit_ids": [u["unit_id"] for u in chunk["source_units"]],
                          "source_regions": chunk["source_regions"],
                          "projection_kind": "whole_parent_domain_context_no_conclusion"}
        citations.append(resolved)
        contents.append(projection["text"])
        projections.append({"parent_chunk_id": chunk["chunk_id"], "unit_ids": projection["unit_ids"],
                            "quoted_original": projection["text"], "source_regions": projection["source_regions"],
                            "projection_kind": projection["projection_kind"],
                            "precise_highlight_available": False})
        if chunk.get("note_ids"):
            conditions.extend(chunk["note_ids"])
    if not citations:
        return {**base, "status": "conflict", "reason": "citation_rejected", "rejected_citations": rejected_citations}
    # Conditions are preserved as source text, not invented from the caller.
    source_conditions = []
    for text in contents:
        text = text.split("[Page context; applicability to this row unverified]", 1)[0]
        if re.search(r"\b(?:only|if|when|before|after|depends|must|require|warning|note|not supported|always|recommended|recommend|switching|uncheck|check the|make sure|may|might)\b|可能|仅|僅|如果|若|之前|符合|需|必須|必须|應|应|注意|不支持|不支援|搭配|取決|條件|条件|以.*較短|時間較短者", text, re.I):
            # A condition can wrap across physical lines. Preserve the complete
            # selected source unit/row and its note, not just the trigger line.
            source_conditions.append(" ".join(text.split()))
    request_conditions = request.get("conditions", {})
    # Query selectors (capacity, motherboard, BIOS version) identify evidence;
    # their presence does not prove a compatibility prerequisite is satisfied.
    conditional = bool(source_conditions)
    predicate = request.get("predicate", "source_statement")
    if predicate not in {"source_statement", "evidence_admissibility"}:
        return {**base, "status": "insufficient", "reason": "predicate_requires_approved_facts_or_domain_tool",
                "related_source_evidence": citations, "evidence_text": "\n\n".join(contents), "conditions": sorted(set(source_conditions)),
                "selector_conditions": request_conditions, "capability_status": "evidence_only_no_domain_conclusion", "evidence_projection": projections}
    return {**base, "status": "conditional" if conditional else "supported", "reason": "source_evidence_with_conditions" if conditional else "source_evidence_located", "citations": citations, "evidence_text": "\n\n".join(contents), "conditions": sorted(set(source_conditions)), "source_condition_note_ids": sorted(set(conditions)), "selector_conditions": request_conditions, "rejected_citations": rejected_citations, "evidence_projection": projections}


def fault_replay(root: Path, request: dict, results: list[dict]) -> dict:
    """Controlled test driver: faults alter reference objects, never source bytes.

    This helper is not an online tool and does not consume expected answers.
    """
    state = request.get("evidence_state", "available")
    if state == "available":
        return replay_evidence(root, request, results)
    affected = copy.deepcopy([r for r in results if r["document"]["sample_id"] in request.get("sample_ids", [])])
    if not affected:
        return {"status": "insufficient", "reason": "fault_source_unavailable", "citations": [], "evidence_text": ""}
    for result in affected:
        doc = result["document"]
        if state == "withdrawn":
            doc["publication_state"] = "withdrawn"
        elif state == "broken_reference":
            doc["source_path"] = "eval/knowledge/__missing_reference__.pdf"
        elif state == "missing_sha":
            doc["source_sha256"] = None
        elif state == "sha_mismatch":
            doc["source_sha256"] = "0" * 64
        elif state == "wrong_revision":
            doc["document_version"] = "synthetic-wrong-revision"
        elif state == "conflicting":
            # An explicit unresolved conflict object is itself a disqualifier.
            doc["unresolved_conflict"] = {"kind": "synthetic_fixture", "source_family": doc.get("source_family")}
        elif state == "wrong_caption":
            for chunk in result["chunks"]:
                chunk["chunk_type"] = "figure_description"
                chunk["caption_relation"] = "wrong"
        elif state != "unauthorized":
            raise ValueError("unsupported controlled fault state")
    if state == "unauthorized":
        return {**replay_evidence(root, request, affected, authorized=False), "synthetic_fault": True}
    return {**replay_evidence(root, request, affected), "synthetic_fault": True}
