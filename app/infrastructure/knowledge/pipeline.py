"""Deterministic, offline source → candidate → chunk → citation preparation."""

from __future__ import annotations

import copy
import json
import re
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from .contracts import CHUNKER_VERSION, PARSER_VERSION, PIPELINE_VERSION, SourceRegion, canonical_json, chunk_linkage, clean_text, file_sha256, identity, language_of, normalized_identity, source_path, text_sha256, token_estimate, write_jsonl
from .extractors import extract_html, extract_image, extract_json, extract_pdf
from .telemetry import measure, record_run, scope


def _uuid(*parts: Any) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, canonical_json(parts)))


def _join_continuations(tables: list[dict], profile: dict, document: dict) -> list[dict]:
    used: set[str] = set()
    joined = []
    for group in profile.get("continuations", []):
        selected = [t for p in group["pages"] for t in tables if t.get("physical_page") == p and t.get("source_table_index", 0) == group.get("table_index", 0)]
        if len(selected) != len(group["pages"]):
            raise ValueError("declared continuation pages do not contain the selected table")
        first = selected[0]
        if any(t["column_count"] != first["column_count"] or [normalized_identity(h) for h in t["headers"]] != [normalized_identity(h) for h in first["headers"]] for t in selected[1:]):
            raise ValueError("continuation header or column mismatch")
        merged = copy.deepcopy(first)
        merged["logical_table_id"] = identity("logical-table", document["document_id"], group["logical_key"], document["document_version"])
        merged["table_id"] = merged["logical_table_id"]
        merged["rows"], merged["cells"], merged["source_regions"], merged["notes"] = [], [], [], []
        merged["physical_regions"] = []
        for table in selected:
            offset = len(merged["rows"])
            for row in table["rows"]:
                merged["rows"].append({**row, "row_index": offset + row["row_index"], "physical_table_id": table["table_id"]})
            merged["cells"].extend(table["cells"])
            merged["source_regions"].extend(table["source_regions"])
            merged["notes"].extend(table["notes"])
            merged["physical_regions"].append({"table_id": table["table_id"], "source_regions": table["source_regions"], "header_source": table["header_source"]})
            used.add(table["table_id"])
        merged["row_count"] = len(merged["rows"])
        merged["continuation_basis"] = group.get("basis", "explicit profile plus equal source/header/column validation")
        joined.append(merged)
    return [t for t in tables if t["table_id"] not in used] + joined


def _scope_matches(document: dict, request: dict) -> tuple[bool, str | None]:
    scope = document.get("scope", {})
    models = scope.get("models") or ([scope["document_model"]] if scope.get("document_model") else [])
    model = request.get("model")
    if model and not models:
        return False, "exact_model_scope_unknown"
    if model and models and normalized_identity(model) not in {normalized_identity(m) for m in models}:
        return False, "identity_mismatch"
    pcb = request.get("pcb_revision")
    if pcb is not None:
        if scope.get("pcb_revision") is None:
            return False, "pcb_revision_unknown"
        if str(pcb) != str(scope["pcb_revision"]):
            return False, "pcb_revision_mismatch"
    revision = request.get("requested_revision")
    if revision and revision not in {document["document_version"], document.get("source_version_label")}:
        return False, "wrong_revision"
    return True, None


def _chunk(document: dict, kind: str, text: str, regions: list[dict], section: list[str], **extra: Any) -> dict:
    text = clean_text(text)
    payload = {"document_id": document["document_id"], "document_version": document["document_version"], "chunk_type": kind, "content": text, "source_regions": regions, "section_path": section, "chunker_version": CHUNKER_VERSION}
    chunk_id = _uuid("knowledge-chunk", payload)
    scope = {"document_scope": document.get("scope", {}), "source_context": document.get("source_context", {}), "source_version": document["document_version"]}
    context = "\n".join(s for s in [document.get("title", ""), "Applicability: " + canonical_json(scope), " / ".join(section), text] if s)
    record = {**payload, "chunk_id": chunk_id, "content_sha256": text_sha256(text), "embedding_text": context, "embedding_text_sha256": text_sha256(context), "token_count": token_estimate(context), "token_count_method": "cjk_codepoints_plus_non_cjk_utf8_quarters:v1:approximate", "language_detected": language_of(text), "canonical_evidence_id": identity("evidence", document["document_id"], regions), "source_sha256": document["source_sha256"], "applicability_scope": scope, "review_status": "pending", "k1_reference_only": True, "eligible_for_import": False, "eligible_for_online": False, "extraction_method": "native", **extra}
    record["linkage_sha256"] = text_sha256(canonical_json(chunk_linkage(record)))
    return record


def _source_units(elements: list[dict]) -> list[dict]:
    """Keep bounded source sentences/bullets with original element extents.

    These are evidence projections, not new approved facts or precise sentence
    boxes. PDF wrapped lines stay joined; a new bullet/page or a clear vertical
    paragraph gap is a boundary. Qualifying follow-up sentences remain attached.
    """
    groups, current = [], []
    def flush():
        if current:
            groups.append(list(current)); current.clear()
    for element in elements:
        text = element["text"].strip()
        if not text:
            continue
        if current:
            previous = current[-1]
            left, right = previous["source_regions"][0], element["source_regions"][0]
            different_page = (left.get("page_number"), left.get("coordinate_space")) != (right.get("page_number"), right.get("coordinate_space"))
            pdf = right.get("coordinate_space") == "cropbox_rotated_display"
            gap = right.get("bbox_norm", [0, 0, 0, 0])[1] - left.get("bbox_norm", [0, 0, 0, 0])[3]
            # HTML elements already represent real paragraph/list-item boundaries.
            if different_page or right.get("coordinate_space") == "html_dom" or re.match(r"^[●•▪⚠]", text) or text in {"Important", "Warning", "Note"} or (pdf and gap > .012):
                flush()
        current.append(element)
    flush()
    units = []
    sentence_boundary = re.compile(r"(?<=[。！？!?])|(?<=[.])(?=\s+[A-Z])")
    qualifier = re.compile(r"^(?:only\b|if\b|provided\b|unless\b|except\b|before\b|after\b|otherwise\b|however\b|this\b|these\b|it\b|仅|僅|但|ただし|この)", re.I)
    for group in groups:
        text = "\n".join(e["text"] for e in group).strip()
        parts = [p.strip() for p in sentence_boundary.split(text) if p.strip()]
        merged = []
        for part in parts:
            if merged and qualifier.match(part):
                merged[-1] += " " + part
            else:
                merged.append(part)
        for part in merged:
            # Locate the quoted substring back to intersecting source elements;
            # wrapped whitespace is normalized only for substring matching.
            cursor, selected = 0, []
            start = text.find(part)
            if start < 0:
                selected = group  # joined qualifier: truthful paragraph extent
            else:
                end = start + len(part)
                for element in group:
                    stop = cursor + len(element["text"])
                    if cursor < end and stop > start:
                        selected.append(element)
                    cursor = stop + 1
            selected = selected or group
            regions = [r for e in selected for r in e["source_regions"]]
            ids = [e["element_id"] for e in selected]
            units.append({"unit_id": identity("source-unit", ids, part, regions), "text": part,
                          "element_ids": ids, "source_regions": regions,
                          "coordinate_precision": "source_element_extent",
                          "precise_highlight_available": False})
    return units


def _render_table_rows(table: dict, rows: list[dict]) -> tuple[str, list[dict]]:
    """Render one original cell once, retaining the grid's explicit spans."""
    cells = {cell["cell_id"]: cell for cell in table["cells"]}
    positions: dict[str, list[list[int]]] = {}
    for row in table["rows"]:
        for column, cell_id in enumerate(row["cell_ids"]):
            positions.setdefault(cell_id, []).append([row["row_index"] + 1, column + 1])
    selected_ids = {cell_id for row in rows for cell_id in row["cell_ids"]}
    merged = []
    labels = {}
    for cell_id in sorted(selected_ids, key=lambda key: positions[key][0]):
        cell = cells.get(cell_id, {})
        if len(positions[cell_id]) <= 1 and cell.get("rowspan", 1) == 1 and cell.get("colspan", 1) == 1:
            continue
        label = "M" + str(len(merged) + 1)
        labels[cell_id] = label
        columns = sorted({p[1] for p in positions[cell_id]})
        merged.append({"label": label, "cell_id": cell_id,
                       "value": cell.get("text", next(row["values"][i] for row in rows for i, key in enumerate(row["cell_ids"]) if key == cell_id)),
                       "source_grid_row": cell.get("row_index", 0) + 1,
                       "source_grid_column": cell.get("column_index", 0) + 1,
                       "rowspan": cell.get("rowspan", 1), "colspan": cell.get("colspan", 1),
                       "data_positions": positions[cell_id], "columns": columns,
                       "headers": [table["headers"][i - 1] for i in columns],
                       "source_regions": cell.get("source_regions", [])})
    seen = {}
    rendered = []
    for row in rows:
        values = []
        for column, (value, cell_id) in enumerate(zip(row["values"], row["cell_ids"]), 1):
            if cell_id not in labels:
                values.append(value)
            elif cell_id in seen:
                first_row, first_col = seen[cell_id]
                values.append(f"[same merged cell {labels[cell_id]} as data row {first_row} column {first_col}]")
            else:
                seen[cell_id] = (row["row_index"] + 1, column)
                values.append(value + f" [merged cell {labels[cell_id]}]")
        rendered.append(" | ".join(values))
    for cell in merged:
        columns = ", ".join(f"{i} ({table['headers'][i - 1]})" for i in cell["columns"])
        data_rows = ", ".join(str(i) for i in sorted({p[0] for p in cell["data_positions"]}))
        rendered.append(f"[Merged cell {cell['label']}: source grid row {cell['source_grid_row']} column {cell['source_grid_column']}; "
                        f"data rows {data_rows}; columns {columns}; rowspan {cell['rowspan']}, colspan {cell['colspan']}; "
                        "one shared original value, not independent values per covered position]")
    return "\n".join(rendered), merged


def _chunks(document: dict, result: dict, profile: dict) -> list[dict]:
    # A failed figure/region must not discard separately parsed source text.
    # Each element/table keeps its own review issues and adoption remains off.
    if result["status"] not in {"usable", "partial"}:
        return []
    chunks = []
    scope_notes = [e for e in result["elements"] if e.get("source_scope_note")]
    pending: list[dict] = []

    def applicable_notes(regions: list[dict]) -> list[dict]:
        # A DOM element may be the containing li while the reviewed target is
        # its child p. Both must refer to the same archived source version.
        return [note for note in scope_notes if any(
            region.get("source_sha256") == target.get("source_sha256")
            and region.get("coordinate_space") == target.get("coordinate_space") == "html_dom"
            and (region.get("xpath") == target.get("xpath")
                 or target.get("xpath", "").startswith(region.get("xpath", "") + "/"))
            for region in regions for target in note.get("applies_to_source_regions", []))]

    def same_language(left: dict, right: dict) -> bool:
        a, b = left.get("language_detected"), right.get("language_detected")
        # A technical label, line-wrapped suffix or bare number is not a new
        # document language. Preserve the surrounding complete paragraph.
        return a == b or a in {None, "und", "zxx"} or b in {None, "und", "zxx"}
    def flush() -> None:
        if not pending:
            return
        text = "\n".join(e["text"] for e in pending)
        regions = [r for e in pending for r in e["source_regions"]]
        notes = applicable_notes(regions)
        units = _source_units(pending)
        for unit in units:
            unit_notes = applicable_notes(unit["source_regions"])
            if unit_notes:
                unit["text"] += "\n" + "\n".join(note["text"] for note in unit_notes)
                unit["source_regions"] += [r for note in unit_notes for r in note["source_regions"]]
                unit["element_ids"] += [note["element_id"] for note in unit_notes]
                unit["scope_notes"] = [{"scope_note_id": note["scope_note_id"],
                                         "applies_to_source_regions": note["applies_to_source_regions"],
                                         "source_review_ref": note.get("source_review_ref")}
                                        for note in unit_notes]
                unit["unit_id"] = identity("scoped-source-unit", unit["element_ids"], unit["text"], unit["source_regions"], unit["scope_notes"])
        if notes:
            text += "\n" + "\n".join(note["text"] for note in notes)
            regions += [r for note in notes for r in note["source_regions"]]
        methods = {e["extraction_method"] for e in pending}
        issues = sorted({i for e in pending + notes for i in e.get("issues", [])})
        chunks.append(_chunk(document, "paragraph", text, regions, pending[0].get("section_path", []), element_ids=[e["element_id"] for e in pending + notes], extraction_method=next(iter(methods)) if len(methods) == 1 else "mixed", issues=issues, k1_usable=not issues, source_units=units, source_condition_texts=[note["text"] for note in notes]))
        pending.clear()
    for element in result["elements"]:
        if not element["text"] or element["element_type"] == "heading" or element.get("source_scope_note"):
            continue
        if pending and (element.get("section_path") != pending[-1].get("section_path") or not same_language(element, pending[-1]) or token_estimate(" ".join(e["text"] for e in pending) + element["text"]) > profile.get("chunk_max_tokens", 800)):
            overlap = []
            for previous in reversed(pending):
                if sum(token_estimate(e["text"]) for e in overlap) >= profile.get("paragraph_overlap_tokens", 80):
                    break
                overlap.insert(0, previous)
            same_section = element.get("section_path") == pending[-1].get("section_path") and same_language(element, pending[-1])
            flush()
            if same_section:
                pending.extend(overlap)
        pending.append(element)
    flush()
    for table in result["tables"]:
        if table.get("document_scope_inheritance_allowed") is False:
            continue
        rows: list[dict] = []
        def flush_rows() -> None:
            if not rows:
                return
            header = table.get("title", "") + "\n" + " | ".join(table["headers"])
            rendered_rows, merged_cells = _render_table_rows(table, rows)
            primary_text = header + "\n" + rendered_rows
            content = primary_text
            note_ids = {n for row in rows for n in row.get("note_ids", [])}
            notes = [n for n in table["notes"] if n["note_id"] in note_ids]
            context_ids = {n for row in rows for n in row.get("context_note_ids", [])}
            context_notes = [n for n in table["notes"] if n["note_id"] in context_ids]
            content += "\n" + "\n".join(n["text"] for n in notes)
            if context_notes:
                content += "\n[Page context; applicability to this row unverified]\n" + "\n".join(n["text"] for n in context_notes)
            regions = table["header_source"] + [r for c in table["cells"] if c["cell_id"] in {v for row in rows for v in row["cell_ids"]} for r in c["source_regions"]] + [r for n in notes + context_notes for r in n["source_regions"]]
            # A row spanning physical pages uses multiple real regions, never a fabricated box.
            if not regions:
                regions = table["source_regions"]
            table_method = table.get("extraction_method", "native")
            method = "ocr" if any(name in table_method.casefold() for name in ("abbyy", "paddle", "qwen", "ocr")) else table_method
            chunks.append(_chunk(document, "table_rows", content, regions, table.get("section_path", []), table_id=table["table_id"], logical_table_id=table.get("logical_table_id"), row_range=[rows[0]["row_index"] + 1, rows[-1]["row_index"] + 1], cell_ids=[v for row in rows for v in row["cell_ids"]], note_ids=sorted(note_ids), context_note_ids=sorted(context_ids), headers=table["headers"], source_fields=(dict(zip(table["headers"], rows[0]["values"])) if not merged_cells and len(rows) == 1 and all(table["headers"]) and len(set(table["headers"])) == len(table["headers"]) else {}), primary_text=primary_text, source_condition_texts=[n["text"] for n in notes], source_context_texts=[n["text"] for n in context_notes], merged_cells=merged_cells, table_text_renderer_version="explicit-shared-cell:k1.1", table_extraction_method=table_method, extraction_method=method, k1_usable=not table["issues"], issues=table["issues"], oversize_complete_row=token_estimate(content) > profile.get("chunk_max_tokens", 800)))
            rows.clear()
        for row in table["rows"]:
            candidate = " | ".join(row["values"])
            if rows and (len(rows) >= profile.get("table_rows_per_chunk", 1) or token_estimate("\n".join(" | ".join(r["values"]) for r in rows) + candidate) > profile.get("chunk_max_tokens", 800) // 2):
                flush_rows()
            rows.append(row)
        flush_rows()
    for figure in result["figures"]:
        description = figure.get("reviewed_description")
        if description and figure.get("review_status") == "content_verified":
            source_context = [e["text"] for e in figure.get("source_text_evidence", [])]
            text = "\n".join(v for v in [figure.get("caption"), description, *source_context, *figure.get("limitations", [])] if v)
            chunks.append(_chunk(document, "figure_description", text,
                                 figure["source_regions"] + figure.get("caption_regions", []) + figure.get("related_regions", []), [],
                                 figure_id=figure["figure_id"], caption_relation=figure.get("caption_relation"),
                                 extraction_method="reviewed_visual_description", k1_usable=True,
                                 source_review_ref=figure.get("review_evidence"), description_is_source_text=False))
    for i, chunk in enumerate(chunks):
        chunk["chunk_index"] = i
    return chunks


def _facts(document: dict, result: dict) -> list[dict]:
    facts = []
    for table in result["tables"]:
        if table.get("document_scope_inheritance_allowed") is False:
            continue
        for row in table["rows"]:
            notes = [n for n in table["notes"] if n["note_id"] in row["note_ids"]]
            facts.append({"candidate_id": _uuid("fact-candidate", document["document_id"], table["table_id"], row["row_index"], row["values"]), "document_id": document["document_id"], "document_version": document["document_version"], "subject": row["values"][0] if row["values"] else None, "predicate": "source_table_row", "value": {"headers": table["headers"], "values": row["values"]}, "conditions": {"scope": document["scope"], "notes": [n["text"] for n in notes]}, "evidence": {"table_id": table["table_id"], "row_range": [row["row_index"] + 1, row["row_index"] + 1], "cell_ids": row["cell_ids"], "note_ids": row["note_ids"]}, "review_status": "candidate", "facts_approved": False, "eligible_for_import": False, "issues": table["issues"]})
            fact = facts[-1]
            fields = dict(zip(table["headers"], row["values"])) if all(table["headers"]) and len(set(table["headers"])) == len(table["headers"]) else {}
            if {"PartNo", "RunSpeed", "DIMM"} <= fields.keys():
                fact.update(subject=fields["PartNo"], predicate="memory_qvl_observation")
            elif {"download_version", "download_description", "download_release"} <= fields.keys():
                fact.update(subject=fields["download_version"], predicate="bios_release_observation")
            fact["value"]["source_fields"] = fields
            fact["conditions"]["source_context"] = document.get("source_context", {})
            fact["conditions"]["unresolved_context_notes"] = [n for n in table["notes"] if n["note_id"] in row.get("context_note_ids", [])]
            fact["conditions"]["applicability_review_status"] = "pending"
    for element in result["elements"]:
        if re.search(r"\b(?:only|if|must|always|not supported|before)\b|必须|必須|不支持|不支援|注意", element["text"], re.I):
            facts.append({"candidate_id": _uuid("condition-observation", document["document_id"], element["element_id"]),
                          "document_id": document["document_id"], "document_version": document["document_version"],
                          "subject": document.get("scope", {}).get("document_model"), "predicate": "unclassified_source_condition",
                          "value": {"source_text": element["text"], "language": element["language_detected"]},
                          "conditions": {"scope": document["scope"], "applicability_review_status": "pending"},
                          "evidence": {"element_ids": [element["element_id"]], "source_regions": element["source_regions"]},
                          "review_status": "candidate", "facts_approved": False, "eligible_for_import": False,
                          "issues": element.get("issues", [])})
    return facts


def _apply_content_review(path: Path, document: dict, extracted: dict, profile: dict) -> None:
    annotation = profile.get("reviewed_source_annotation")
    if not annotation:
        return
    if annotation["source_sha256"] != document["source_sha256"] or annotation["source_version"] != document["document_version"]:
        raise ValueError("content review is for another source or revision")
    language_review = annotation.get("language_review", {})
    document["language_review"] = language_review
    document["review_annotation_sha256"] = profile.get("review_annotation_file_sha256")
    for reviewed in annotation.get("figures", []):
        if reviewed["source_sha256"] != document["source_sha256"] or reviewed["source_version"] != document["document_version"]:
            raise ValueError("figure review source/version mismatch")
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(str(path)) as pdf:
            def region(number: int, box: list) -> dict:
                page = pdf[number - 1]
                width, height = page.get_size()
                return SourceRegion(source_sha256=document["source_sha256"], page_index=number-1, page_number=number,
                                    coordinate_space="cropbox_rotated_display", page_width=width, page_height=height,
                                    page_unit="pt", bbox_norm=box).model_dump(exclude_none=True)
            source_regions = [region(reviewed["page_number"], reviewed["bbox_norm"])]
            caption_regions = [region(reviewed["page_number"], reviewed["caption_bbox_norm"])] if reviewed.get("caption_bbox_norm") else []
            related = [region(r["page_number"], r["bbox_norm"]) for r in reviewed.get("related_source_regions", [])]
        extracted["figures"].append({**reviewed, "figure_id": identity("figure", document["document_id"], source_regions),
                                     "document_id": document["document_id"], "document_version": document["document_version"],
                                     "source_regions": source_regions, "caption_regions": caption_regions, "related_regions": related,
                                     "review_evidence": reviewed.get("source_review_reference"), "annotation_sha256": profile.get("review_annotation_file_sha256"),
                                     "extraction_method": "independent_visual_annotation", "eligible_for_import": False, "facts_approved": False})


def prepare_sample(root: Path, sample: dict, artifact_dir: Path) -> dict:
    with scope(sample_id=sample["sample_id"]), measure("sample.total"):
        return _prepare_sample(root, sample, artifact_dir)


def _prepare_sample(root: Path, sample: dict, artifact_dir: Path) -> dict:
    path = source_path(root, sample["source_path"])
    if not path.is_file():
        raise ValueError("source_missing")
    with measure("source.hash"):
        actual = file_sha256(path)
    if actual != sample["source_sha256"]:
        raise ValueError("source_sha_mismatch")
    version = sample.get("source_version") or "sha256:" + actual
    if version != "sha256:" + actual:
        raise ValueError("content version must bind actual source SHA")
    profile = sample.get("parse_profile", {})
    document = {"sample_id": sample["sample_id"], "document_id": sample.get("document_id") or _uuid(sample["document_key"], version), "document_key": sample["document_key"], "version": version, "document_version": version, "source_version_label": sample.get("source_version_label"), "source_sha256": actual, "source_path": sample["source_path"], "source_url": sample["source_url"], "title": sample.get("title", ""), "scope": sample.get("scope", {}), "source_family": sample.get("source_family"), "language_hint": sample.get("language"), "provenance_kind": sample.get("provenance_kind", "real_official"), "derived_from": sample.get("derived_from"), "boundary_tags": sample.get("boundary_tags", []), "publication_state": "not_published", "review_status": "pending", "facts_approved": False, "eligible_for_import": False, "pipeline_version": PIPELINE_VERSION, "parser_version": PARSER_VERSION, "processing_config_sha256": identity("config", profile).split(":", 1)[1]}
    fmt = sample.get("format") or path.suffix.lstrip(".")
    document["source_encoding"] = profile.get("encoding", "utf-8")
    context = profile.get("source_context_candidate", {})
    if context and (context.get("source_sha256") != actual or context.get("source_version") != version):
        raise ValueError("source context belongs to another source/revision")
    document["source_context"] = context
    if context.get("source_url"):
        document["source_url_original_annotation"] = document["source_url"]
        document["source_url"] = context["source_url"]
    with measure("parse.total", source_format=fmt):
        if fmt in {"html", "htm", "rendered_html"}:
            extracted = extract_html(path, document, profile)
        elif fmt == "pdf":
            extracted = extract_pdf(path, document, profile, artifact_dir, sample.get("pages"))
        elif fmt == "json":
            extracted = extract_json(path, document, profile)
        elif fmt in {"png", "jpg", "jpeg", "image", "webp"}:
            extracted = extract_image(path, document, profile, artifact_dir)
        else:
            raise ValueError("unsupported_source_format")
    with measure("tables.join_continuations"):
        extracted["tables"] = _join_continuations(extracted["tables"], profile, document)
    document["title"] = document["title"] or extracted.get("title", "")
    document["parse_status"] = extracted["status"]
    document["issues"] = extracted.get("issues", [])
    document["excluded_regions"] = extracted.get("excluded_regions", [])
    with measure("annotations.apply"):
        _apply_content_review(path, document, extracted, profile)
    languages = {language_of(e["text"]) for e in extracted["elements"] if e["text"]}
    languages |= {language_of(" ".join(r["values"])) for t in extracted["tables"] for r in t["rows"]}
    natural = languages - {"und", "zxx"}
    document["language_detected"] = "multilingual" if len(natural) > 1 else next(iter(natural)) if natural else "zxx" if "zxx" in languages else "und"
    document["languages_detected"] = sorted(languages)
    if extracted["status"] == "no_body":
        document["language_detected"] = "und"
    reviewed_language = document.get("language_review", {})
    if reviewed_language.get("review_status") == "content_verified":
        document["body_script_triage"] = document["language_detected"]
        document["language_detected"] = reviewed_language["language"]
        document["languages_detected"] = reviewed_language.get("languages", [reviewed_language["language"]])
    with measure("chunks.build"):
        chunks = _chunks(document, extracted, profile)
    with measure("facts.build_candidates"):
        facts = _facts(document, extracted)
    for record in extracted["pages"]:
        record.update(document_id=document["document_id"], document_version=version, source_sha256=actual)
    for key in ["elements", "tables", "figures"]:
        for record in extracted[key]:
            record["sample_ids"] = [sample["sample_id"]]
    for record in chunks:
        record["sample_ids"] = [sample["sample_id"]]
    return {"document": document, **extracted, "chunks": chunks, "fact_candidates": facts, "applicability": {"document_id": document["document_id"], "scope": document["scope"], "mapping_status": "candidate" if document["scope"].get("document_model") or document["scope"].get("models") else "topic_or_unresolved", "product_id": None, "approved": False}}


def load_preparation(output: Path) -> list[dict]:
    """Reload the immutable offline records, keeping per-sample source scopes.

    A single physical manual can have several language/page views. The mapping
    stores their individual processing state; it is not a second document.
    """
    def read(name: str) -> list[dict]:
        return [json.loads(s) for s in (output / (name + ".jsonl")).read_text(encoding="utf-8").splitlines() if s.strip()]
    docs = {d["document_id"]: d for d in read("documents")}
    mappings = read("sample-document-mapping")
    records = {key: read(name) for key, name in [("pages", "pages"), ("elements", "elements"), ("tables", "tables"), ("figures", "figures"), ("chunks", "chunks"), ("fact_candidates", "fact-candidates")]}
    results = []
    for mapping in mappings:
        doc = {**docs[mapping["document_id"]], **mapping.get("sample_document", {}), "sample_id": mapping["sample_id"]}
        item = {"document": doc}
        for key, rows in records.items():
            item[key] = [r for r in rows if mapping["sample_id"] in r.get("sample_ids", []) or (not r.get("sample_ids") and r.get("document_id") == doc["document_id"])]
        results.append(item)
    return results


def run_preparation(root: Path, samples: list[dict], output: Path) -> dict:
    if output.exists() and any(output.iterdir()):
        raise ValueError("output must be a new empty directory")
    output.mkdir(parents=True, exist_ok=True)
    with record_run(output):
        return _run_preparation(root, samples, output)


def _run_preparation(root: Path, samples: list[dict], output: Path) -> dict:
    results, errors = [], []
    for sample in samples:
        try:
            results.append(prepare_sample(root, sample, output / "artifacts"))
        except (ValueError, OSError, KeyError, RuntimeError) as exc:
            errors.append({"sample_id": sample["sample_id"], "status": "rejected", "reason": str(exc), "exception_type": type(exc).__name__})
    with measure("artifacts.serialize"):
        return _write_preparation(samples, results, errors, output)


def _write_preparation(samples: list[dict], results: list[dict], errors: list[dict], output: Path) -> dict:
    grouped_docs: dict[str, dict] = {}
    for result in results:
        doc = result["document"]
        if doc["document_id"] not in grouped_docs:
            grouped_docs[doc["document_id"]] = {**doc, "sample_ids": [], "languages_detected": []}
        current = grouped_docs[doc["document_id"]]
        current["sample_ids"].append(doc["sample_id"])
        current["languages_detected"] = sorted(set(current["languages_detected"] + doc["languages_detected"]))
        natural = set(current["languages_detected"]) - {"und", "zxx"}
        current["language_detected"] = "multilingual" if len(natural) > 1 else next(iter(natural)) if natural else doc["language_detected"]
    write_jsonl(output / "documents.jsonl", list(grouped_docs.values()))
    write_jsonl(output / "sample-document-mapping.jsonl", [{"sample_id": s["document"]["sample_id"], "document_id": s["document"]["document_id"], "document_version": s["document"]["document_version"], "processing_config_sha256": s["document"]["processing_config_sha256"], "sample_document": s["document"]} for s in results])
    for name, key in [("pages", "pages"), ("elements", "elements"), ("tables", "tables"), ("figures", "figures"), ("chunks", "chunks"), ("fact-candidates", "fact_candidates"), ("applicability", "applicability")]:
        rows = [item for result in results for item in (result[key] if isinstance(result[key], list) else [result[key]])]
        id_field = {"elements": "element_id", "tables": "table_id", "figures": "figure_id", "chunks": "chunk_id", "fact-candidates": "candidate_id"}.get(name)
        if id_field:
            unique: dict[str, dict] = {}
            for row in rows:
                if row[id_field] in unique:
                    original = unique[row[id_field]]
                    original["sample_ids"] = sorted(set(original.get("sample_ids", []) + row.get("sample_ids", [])))
                else:
                    unique[row[id_field]] = row
            rows = list(unique.values())
        if name == "chunks":
            per_doc: Counter = Counter()
            for row in rows:
                row["chunk_index"] = per_doc[row["document_id"]]
                per_doc[row["document_id"]] += 1
        write_jsonl(output / f"{name}.jsonl", rows)
    write_jsonl(output / "errors.jsonl", errors)
    summary = {"pipeline_version": PIPELINE_VERSION, "input_samples": len(samples), "processed_samples": len(results), "rejected_samples": len(errors), "parse_statuses": dict(Counter(r["document"]["parse_status"] for r in results)), "unique_source_files": len({r["document"]["source_sha256"] for r in results}), "unique_document_versions": len({r["document"]["document_id"] for r in results}), "chunks": sum(len(r["chunks"]) for r in results), "facts_approved": 0, "database_writes": 0, "embedding_calls": 0, "formal_indexes_created": 0}
    (output / "summary.json").write_text(canonical_json(summary) + "\n", encoding="utf-8")
    return {"summary": summary, "results": results, "errors": errors}
