"""Whole-corpus narrative drafts with explicit layout and review boundaries.

No model, OCR, database or approval side effects. K3 elements are immutable input.
"""
from collections import Counter
import re

from .contracts import canonical_json, identity, language_of, text_sha256, token_estimate

VERSION = "oria.knowledge.k4.bulk-text:v1"
CHUNKER = "complete-paragraphs-heading-language-budget:k4.bulk.1"
FLAGS = {"facts_approved": False, "eligible_for_import": False,
         "eligible_for_online": False, "eligible_for_rule_use": False}
TOPICS = {
    "cpu_bios": r"\b(?:BIOS|UEFI|CPU|processor)\b|处理器|處理器|プロセッサ",
    "memory": r"\b(?:DDR[345]?|DRAM|DIMM|memory|XMP|EXPO|ECC)\b|内存|記憶體|メモリ",
    "power": r"\b(?:PSU|power supply|modular cable|12V|EPS|watt)\b|电源|供电|電源|供電",
    "interface": r"\b(?:SATA|PCIe|PCI-E|USB|M\.2|HDMI|DisplayPort)\b|接口|插槽|連接埠",
    "installation": r"\b(?:install\w*|mount\w*|socket|bracket|cooler|chassis)\b|安装|安裝|散热|散熱|机箱|機殼",
    "upgrade_troubleshooting": r"\b(?:upgrade|troubleshoot|boot|driver|update)\b|升级|升級|故障|开机|開機|驱动|驅動",
    "performance_software": r"\b(?:benchmark|PassMark|Blender|3DMark|render|software|system requirements)\b|跑分|渲染|软件|軟體",
}
GUIDANCE = re.compile(
    r"\b(?:must|should|only|cannot|can't|do not|not supported|require[sd]?|recommend\w*|"
    r"before|after|when|if|support[sd]?|install\w*|connect\w*|ensure|check|avoid|"
    r"enable[sd]?|disable[sd]?|refer|update|maximum|minimum)\b|"
    r"必须|必須|建议|建議|仅|僅|不可|不能|请|請|支持|支援|安装|安裝|注意|"
    r"如果|若|当|當|需要|需先|取决|取決|前提|制限|必要|場合|対応", re.I)
PAGE_NUMBER = re.compile(r"^(?:[-–—]\s*)?(?:Page\s*)?\d+(?:\s*(?:of|/|sur)\s*\d+)?(?:\s*[-–—])?$", re.I)
FINISHED = re.compile(r"[.!?。！？][\"'）)\]]?$")
KANA_LETTER = re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff]")


def _unique(values):
    return list({canonical_json(value): value for value in values}.values())


def _base(document):
    return {key: document[key] for key in ("document_id", "document_version", "source_sha256")}


def _controls(document, controls):
    if isinstance(controls, dict):
        controls = [controls] if "decision" in controls else controls.get(document["source_sha256"], [])
    return [c for c in (controls or []) if c.get("source_sha256", document["source_sha256"]) == document["source_sha256"]]


def _block_reason(document, controls):
    decisions = {c.get("decision") for c in _controls(document, controls)}
    if "exclude_entire_source_from_K4_content" in decisions:
        return "source_content_control_excluded"
    if "page_scope_review_required" in decisions:
        return "mixed_source_page_scope_pending"
    if document.get("parse_status") in {"no_body", "failed", "error", "unparsed"}:
        return "source_body_unavailable"
    return None


def _page(element):
    return next((r.get("page_number") for r in element.get("source_regions", [])
                 if r.get("page_number") is not None), None)


def _box(element):
    return next((r.get("bbox_norm") for r in element.get("source_regions", [])
                 if r.get("bbox_norm")), None)


def _strong_language(element):
    text = element.get("text", "")
    language = _body_language(text)
    if language in {"und", "zxx"} or token_estimate(text) < 8:
        return None
    return language


def _body_language(text):
    # Middle-dot/prolonged-sound punctuation alone does not prove Japanese.
    # Keep global K3 language history untouched; this is the K4 annotation only.
    if KANA_LETTER.search(text):
        return "ja"
    return language_of(text.replace("\u30fb", "").replace("\u30fc", ""))


def _mixed_line_scripts(text):
    cyrillic = bool(re.search(r"[\u0400-\u052f]", text))
    east_asian = bool(KANA_LETTER.search(text) or re.search(r"[\u3400-\u9fff]", text))
    other = sum(bool(re.search(pattern, text)) for pattern in
                (r"[\u0600-\u06ff]", r"[\u0e00-\u0e7f]", r"[\uac00-\ud7af]"))
    # English CPU/DDR names inside Japanese/Chinese are normal. Interleaving
    # Cyrillic with East Asian prose, or three unrelated non-Latin scripts on
    # one extracted line, is layout evidence requiring review.
    return (cyrillic and east_asian) or sum((cyrillic, east_asian, bool(other))) >= 3


def _content_role_proven(element, document):
    annotation = element.get("k4_content_role", {})
    evidence = annotation.get("evidence", {})
    if annotation.get("role") not in {"chrome", "navigation", "form"}:
        return False
    if evidence.get("source_sha256") != document["source_sha256"]:
        return False
    return bool(evidence.get("xpath") and any(
        evidence["xpath"] == region.get("xpath")
        for region in element.get("source_regions", [])
        if region.get("source_sha256") == document["source_sha256"]
        and region.get("coordinate_space") == "html_dom"))


def _layout_risks(elements):
    risks = set()
    for element in elements:
        if element.get("extraction_method") == "ocr":
            risks.add("ocr_content_semantic_review_pending")
        if element.get("issues"):
            risks.update(element["issues"])
        text = element.get("text", "")
        if _mixed_line_scripts(text):
            risks.add("mixed_script_reading_order_pending")
        if "\ufffd" in text:
            risks.add("text_encoding_review_required")
        words = re.findall(r"\b\w+\b", text)
        if len(words) >= 20 and sum(len(w) == 1 for w in words) / len(words) > .5:
            risks.add("interleaved_or_spaced_glyph_layout_suspected")
    # A single native line crossing two text columns cannot be separated safely.
    # Separate same-height boxes on a page are direct evidence of column layout.
    boxed = [(e, _box(e)) for e in elements if _box(e)]
    for index, (_, left) in enumerate(boxed):
        for _, right in boxed[index + 1:index + 8]:
            vertical = min(left[3], right[3]) - max(left[1], right[1])
            if vertical > min(left[3]-left[1], right[3]-right[1]) * .5:
                if left[2] + .04 < right[0] or right[2] + .04 < left[0]:
                    risks.add("multi_column_reading_order_pending")
    return sorted(risks)


def _paragraphs(elements, is_pdf):
    """Never cut an input element; reconstruct only adjacent same-page lines."""
    if not is_pdf:
        return [[element] for element in elements]
    paragraphs, current = [], []
    for element in elements:
        previous = current[-1] if current else None
        box, previous_box = _box(element), _box(previous) if previous else None
        gap = box[1] - previous_box[3] if box and previous_box else 0
        line_height = previous_box[3] - previous_box[1] if previous_box else 0
        boundary = previous and (previous.get("element_type") == "heading" or
                                 element.get("element_type") == "heading" or
                                 FINISHED.search(previous.get("text", "").strip()) or
                                 (line_height and gap > line_height * 1.5))
        if boundary:
            paragraphs.append(current)
            current = []
        current.append(element)
    if current:
        paragraphs.append(current)
    return paragraphs


def _text(elements):
    return "\n".join(element["text"] for element in elements)


def _following_page_notes(elements, page_elements):
    """Carry source-leading notes only for an explicit trailing star reference.

    This restores source context, not a claim that every star has been assigned
    to its exact row. The relation remains reviewable and never self-approves.
    """
    if not elements or not re.search(r"\*\s*$", _text(elements)):
        return [], False
    page = _page(elements[-1])
    if page is None:
        return [], False
    notes = []
    for paragraph in _paragraphs(page_elements.get(page + 1, []), True):
        first = paragraph[0]
        box = _box(first)
        if _text(paragraph).lstrip().startswith(("*", "注：", "注:", "Note:")) and (not box or box[1] < .35):
            notes.extend(paragraph)
    return notes, not bool(notes)


def _scope(document, applicability):
    applicability = applicability or {}
    return {"identity_status": applicability.get("status", document.get("identity_status", "unknown")),
            "subject_candidates": applicability.get("matches", []),
            "scope_terms": applicability.get("scope_terms", []),
            "subject_product_id": None, "board_revision": None,
            "review_status": "pending_exact_applicability_review"}


def _chunk(document, elements, section, scope, risks, context_ids, overlap_ids):
    content = _text(elements)
    source_regions = _unique([r for e in elements for r in e.get("source_regions", [])])
    chunk_type = "page_context_draft" if any(x in risks for x in (
        "multi_column_reading_order_pending", "interleaved_or_spaced_glyph_layout_suspected",
        "mixed_script_reading_order_pending", "figure_context_pending")) else "paragraph"
    languages = list(dict.fromkeys(_strong_language(e) for e in elements if _strong_language(e)))
    language = ("mul" if "mixed_script_reading_order_pending" in risks else
                languages[0] if len(languages) == 1 else "mul" if languages else _body_language(content))
    payload = {**_base(document), "chunk_type": chunk_type, "content": content,
               "source_regions": source_regions, "section_path": section,
               "element_ids": [e["element_id"] for e in elements], "chunker_version": CHUNKER}
    chunk_id = identity("k4-bulk-chunk", payload)
    embedding_text = "\n".join([*section, content])
    result = {**payload, **FLAGS, "chunk_id": chunk_id,
              "content_sha256": text_sha256(content), "embedding_text": embedding_text,
              "embedding_text_sha256": text_sha256(embedding_text),
              "token_count": token_estimate(embedding_text),
              "token_count_method": "cjk_codepoints_plus_non_cjk_utf8_quarters:v1:approximate",
              "oversize_complete_unit": token_estimate(embedding_text) > 800,
              "renderer_version": VERSION, "review_status": "draft",
              "content_check_status": "structural_draft_pending_independent_source_check",
              "semantic_review_status": "pending", "language_tag": language,
              "languages_present": languages or [language], "language_review_status": "automatic_pending_review",
              "applicability_scope": scope, "source_independence_key": document["source_sha256"],
              "canonical_evidence_id": identity("k4-bulk-evidence", document["source_sha256"], source_regions),
              "source_units": [{"element_id": e["element_id"], "text": e["text"],
                                "source_regions": e.get("source_regions", [])} for e in elements],
              "extraction_method": "+".join(sorted({e.get("extraction_method", "unknown") for e in elements})),
              "issues": risks, "context_element_ids": context_ids, "overlap_element_ids": overlap_ids,
              "figure_ids": [], "note_ids": [], "parent_page_numbers": sorted({_page(e) for e in elements if _page(e) is not None})}
    if "figure_context_pending" in risks:
        result["semantic_context_kind"] = "figure_context_pending"
    return result


def _candidates(document, chunk, elements):
    if chunk["chunk_type"] == "page_context_draft":
        return []
    domains = [domain for domain, pattern in TOPICS.items()
               if re.search(pattern, chunk["content"], re.I)]
    quoted = [e for e in elements if e.get("element_type") != "heading"
              and GUIDANCE.search(e["text"])]
    if not domains or not quoted:
        return []
    raw = "\n\n".join(e["text"] for e in quoted)
    quote_ids = [e["element_id"] for e in quoted]
    # One source quote remains one observation even when it spans several
    # topics. Topic labels are not separate evidence or separate facts.
    payload = {**_base(document), "predicate": "quoted_guidance_observation",
               "domain": domains[0], "domains": domains,
               "chunk_ids": [chunk["chunk_id"]],
               "value": {"raw_fields": {"guidance_text": raw}, "quote_element_ids": quote_ids},
               "source_regions": _unique([r for e in quoted for r in e.get("source_regions", [])])}
    return [{**payload, **FLAGS, "candidate_id": identity("k4-bulk-candidate", payload),
             "subject_product_id": None, "object_product_id": None,
             "review_status": "candidate", "adoption_status": "blocked_pending_review",
             "blockers": sorted(set(["semantic_and_exact_scope_review_required", *chunk["issues"]])),
             "conditions": {"source_context_text": chunk["content"],
                            "applicability_scope": chunk["applicability_scope"],
                            "context_element_ids": chunk["context_element_ids"]},
             "evidence": {"element_ids": chunk["element_ids"], "quote_element_ids": quote_ids,
                          "source_regions": payload["source_regions"]},
             "extraction_method": "deterministic_topic_and_guidance_quote_observation",
             "extraction_version": VERSION}]


def process_document(document, elements, figures, applicability, controls):
    """Return draft chunks/candidates and exactly one disposition per input."""
    result = {key: [] for key in ("chunks", "candidates", "dispositions", "issues")}
    base = _base(document)
    blocked = _block_reason(document, controls)
    dispositions = {}
    active = []
    for element in elements:
        key = element["element_id"]
        reasons = []
        if blocked:
            status, reasons = "blocked", [blocked]
        elif not element.get("text", "").strip():
            status, reasons = "empty", ["empty_text"]
        elif _content_role_proven(element, document):
            status, reasons = "excluded_chrome", [element["k4_content_role"].get("reason_code", "source_dom_chrome_role")]
        elif element.get("element_type") == "source_value":
            status, reasons = "blocked", ["unbound_structured_field_not_narrative"]
        elif element.get("element_type") == "source_context":
            status, reasons = "context_only", ["source_context_not_standalone_knowledge"]
        elif not element.get("source_regions"):
            status, reasons = "blocked", ["source_locator_missing"]
        elif element.get("element_type") not in {"paragraph", "heading"}:
            status, reasons = "blocked", ["unsupported_narrative_element_type"]
        elif (_box(element) and _box(element)[1] > .9 and PAGE_NUMBER.fullmatch(element["text"].strip())):
            status, reasons = "excluded_chrome", ["bottom_margin_page_number_only"]
        else:
            status = "prepared_draft"
            if element.get("k4_content_role"):
                reasons.append("content_role_proof_invalid_ignored")
            active.append(element)
        dispositions[key] = {**base, "input_kind": "element", "input_id": key,
                             "status": status, "reason_codes": reasons, "chunk_ids": []}

    # Each source retains original ordering; language switches and headings stop
    # the running section. PDF pages are parents, not asserted semantic units.
    groups, current, section, source_section, lang, page = [], [], [], [], None, None
    for element in active:
        next_lang = _strong_language(element)
        next_page = _page(element)
        next_section = element.get("section_path", section)
        heading = element.get("element_type") == "heading"
        faq_question = (element["text"].strip().endswith(("?", "？")) and len(element["text"]) < 300)
        boundary = current and (heading or faq_question or next_page != page or
                                (next_lang and lang and next_lang != lang) or
                                (next_section and source_section and next_section != source_section))
        if boundary:
            groups.append((current, section))
            current = []
        if heading or faq_question:
            section = list(next_section) if next_section else []
            if not section or section[-1] != element["text"]:
                section = [*section, element["text"]]
        elif not current and next_section:
            section = list(next_section)
        current.append(element)
        source_section = list(next_section)
        lang = next_lang or lang
        page = next_page
    if current:
        groups.append((current, section))

    scope = _scope(document, applicability)
    figure_pages = {_page(figure) for figure in figures if _page(figure) is not None}
    page_elements = {}
    for element in active:
        if _page(element) is not None:
            page_elements.setdefault(_page(element), []).append(element)
    for group, section in groups:
        risks = _layout_risks(group)
        reviewed_figure_context = any(
            control.get("decision") == "figure_context_pending" and
            re.fullmatch(r"[0-9a-f]{64}", control.get("visual_evidence", {}).get("sha256", "")) and
            control.get("visual_evidence", {}).get("path") and
            any(_page(element) in control.get("physical_pages", []) for element in group)
            for control in _controls(document, controls))
        group_text = _text(group)
        has_same_page_figure = any(_page(element) in figure_pages for element in group)
        dimension_labels = bool(re.search(r"\b\d{2,4}\s*[x×]\s*\d{2,4}\b", group_text))
        short_unlocalized_ocr = (token_estimate(group_text) <= 200 and
                                any(e.get("extraction_method") == "ocr" for e in group) and
                                any("highlight_unavailable" in issue or "whole_image" in issue for issue in risks))
        if reviewed_figure_context or (has_same_page_figure and ((token_estimate(group_text) <= 250 and dimension_labels) or short_unlocalized_ocr)):
            risks = sorted(set([*risks, "figure_context_pending"]))
        paragraphs = _paragraphs(group, _page(group[0]) is not None)
        faq = any(e["text"].strip().endswith(("?", "？")) for e in group[:1])
        # FAQ and suspect-layout parent contexts remain intact, even over budget.
        if faq or any(x in risks for x in ("multi_column_reading_order_pending", "interleaved_or_spaced_glyph_layout_suspected",
                                         "mixed_script_reading_order_pending", "figure_context_pending")):
            slices = [(group, [])]
        else:
            slices, selected, overlap_ids = [], [], []
            for paragraph in paragraphs:
                if selected and token_estimate(_text([*selected, *paragraph])) > 800:
                    slices.append((selected, overlap_ids))
                    tail = []
                    for previous in reversed(_paragraphs(selected, _page(group[0]) is not None)):
                        if token_estimate(_text([*previous, *tail])) > 100:
                            break
                        tail = [*previous, *tail]
                        if token_estimate(_text(tail)) >= 50:
                            break
                    selected = tail
                    overlap_ids = [e["element_id"] for e in tail]
                selected = [*selected, *paragraph]
            if selected:
                slices.append((selected, overlap_ids))
        for selected, overlap_ids in slices:
            source_notes, unresolved_note = _following_page_notes(selected, page_elements)
            selected = [*selected, *source_notes]
            chunk_risks = sorted(set([*risks, *(["cross_page_footnote_pending"] if unresolved_note else [])]))
            ids = [e["element_id"] for e in group]
            selected_ids = {e["element_id"] for e in selected}
            context_ids = [eid for eid in ids if eid not in selected_ids]
            chunk = _chunk(document, selected, section, scope, chunk_risks, context_ids, overlap_ids)
            if source_notes:
                chunk["note_ids"] = [e["element_id"] for e in source_notes]
                chunk["cross_page_note_links"] = [{"element_id": e["element_id"],
                                                   "source_regions": e["source_regions"],
                                                   "relation": "following_page_leading_source_note",
                                                   "exact_row_assignment_review_status": "pending"}
                                                  for e in source_notes]
                chunk["note_link_review_status"] = "source_continuation_retained_exact_row_assignment_pending"
            if faq and chunk["chunk_type"] == "paragraph":
                # Rebuild identity after a semantic type change.
                chunk["chunk_type"] = "faq"
                chunk["chunk_id"] = identity("k4-bulk-faq", chunk["chunk_id"])
            result["chunks"].append(chunk)
            result["candidates"].extend(_candidates(document, chunk, selected))
            for element in selected:
                dispositions[element["element_id"]]["chunk_ids"].append(chunk["chunk_id"])
                if chunk["chunk_type"] == "page_context_draft":
                    dispositions[element["element_id"]]["status"] = "layout_context_pending"
                    dispositions[element["element_id"]]["reason_codes"] = risks

    for figure in figures:
        key = figure["figure_id"]
        reason = blocked or "figure_text_or_visual_relations_unreviewed"
        result["dispositions"].append({**base, "input_kind": "figure", "input_id": key,
                                       "status": "blocked", "reason_codes": [reason], "chunk_ids": []})
    result["dispositions"] = [*dispositions.values(), *result["dispositions"]]
    # Adjacent retrieval links provide explicit continuation; no false claim that
    # a page boundary proves the preceding prerequisite was semantically complete.
    chunks = result["chunks"]
    for index, chunk in enumerate(chunks):
        chunk["chunk_index"] = index
        chunk["previous_chunk_id"] = chunks[index-1]["chunk_id"] if index else None
        chunk["next_chunk_id"] = chunks[index+1]["chunk_id"] if index+1 < len(chunks) else None
    counts = Counter(reason for d in result["dispositions"] for reason in d["reason_codes"])
    for reason, count in sorted(counts.items()):
        result["issues"].append({**base, **FLAGS, "issue_id": identity("k4-bulk-text-issue", base, reason),
                                 "reason_code": reason, "affected_inputs": count,
                                 "review_status": "pending", "blocking_formal_adoption": True})
    return result
