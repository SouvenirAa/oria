"""Streaming K4 table row groups and source observations; never fact approval.

This consumes one immutable K3 table at a time. Field names and cell bindings
are preserved verbatim; typed observations do not establish compatibility.
"""
from collections import Counter
import copy
import re

from .contracts import canonical_json, identity, text_sha256, token_estimate


VERSION = "oria.knowledge.k4.bulk.tables:v1"
FLAGS = {"facts_approved": False, "eligible_for_import": False,
         "eligible_for_online": False, "eligible_for_rule_use": False}

# These are source label shapes, not inferred meanings or units. Recovery is
# deliberately restricted to complete explicit labels, never marketing/model
# lines, arbitrary text, truncated labels, or numeric power-rating rows.
_HEADER_LABELS = {
    "speed", "modulesupplier", "memoryvendor", "vendor", "manufacturer", "density",
    "capacity", "ofranksxdramdevices", "modulepn", "partnumber", "partno", "ssds",
    "chipbrand", "chippn", "timing", "voltage", "memorysocketsupport", "memorysocket",
    "xmp", "expo", "native", "ecc", "rgb", "header", "maxcurrent", "maxpower",
    "defaultspeed", "sharedcontrol", "processor", "cpuno", "cpumodel", "cputype",
    "corename", "stepping", "cpuspeed", "frequency", "wattage", "l2", "l3",
    "validatedsincebios", "biosversion", "version", "date", "description", "note",
    "modelnumber", "securityfeature", "interface", "formfactor", "usercapacitygb",
    "performanceupto", "typicalpowerconsumptionw", "operatingtemperaturec",
    "dimensionshwlmm", "maximumweightg", "powersupplyvoltagev",
    "sequentialreadmbs", "sequentialwritembs", "cpu型号", "处理器型号", "處理器型號",
    "bios版本", "容量", "电压", "電壓", "频率", "頻率", "型号", "型號",
}


def _header_label(text):
    text = re.sub(r"^\s*\*\d+\s*", "", str(text))
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", text.lower())


def repair_table_headers(table):
    """Recover only literal explicit one/two-level header rows with exact spans.

    Returns a new overlay and a provenance record, or the original table/None.
    Original rows, cell texts, geometry, and row identities are never rewritten.
    """
    if any(str(header).strip() for header in table.get("headers", [])):
        return table, None
    rows, cells = table.get("rows", []), table.get("cells", [])
    width = table.get("column_count", 0)
    if len(rows) < 2 or width < 2 or width > 32:
        return table, None
    by_id = {cell.get("cell_id"): cell for cell in cells}
    first = rows[0]
    values, ids = first.get("values", []), first.get("cell_ids", [])
    if len(values) != width or len(ids) != width or not all(ids):
        return table, None
    labels = [_header_label(value) for value in values]
    if not all(label in _HEADER_LABELS for label in labels) or len(set(labels)) < 2:
        return table, None
    if any("..." in str(value) or "…" in str(value) or len(str(value)) > 100 for value in values):
        return table, None
    first_cells = [by_id.get(cell_id) for cell_id in ids]
    if any(cell is None for cell in first_cells):
        return table, None
    if any(type(cell.get("rowspan", 1)) is not int or cell.get("rowspan", 1) not in (1, 2)
           for cell in first_cells):
        return table, None
    depth = max(cell.get("rowspan", 1) for cell in first_cells)
    if any(cell.get("colspan", 1) > 1 for cell in first_cells):
        depth = 2
    if len(rows) <= depth:
        return table, None
    header_rows = rows[:depth]
    evidence_cells = {}
    for row in header_rows:
        if len(row.get("values", [])) != width or len(row.get("cell_ids", [])) != width:
            return table, None
        for column, (value, cell_id) in enumerate(zip(row["values"], row["cell_ids"])):
            cell = by_id.get(cell_id)
            if cell is None or not cell.get("source_regions"):
                return table, None
            if any(region.get("source_sha256") != table.get("source_sha256") for region in cell["source_regions"]):
                return table, None
            col, span = cell.get("column_index"), cell.get("colspan", 1)
            start, rspan = cell.get("row_index"), cell.get("rowspan", 1)
            if not all(type(value) is int for value in (col, span, start, rspan)):
                return table, None
            if not (0 <= col <= column < col + span <= width and start <= row["row_index"] < start + rspan <= depth):
                return table, None
            if " ".join(str(value).split()) != " ".join(str(cell.get("text", "")).split()):
                return table, None
            evidence_cells[cell_id] = cell
    headers = []
    for column, parent in enumerate(values):
        child = header_rows[-1]["values"][column]
        if header_rows[-1]["cell_ids"][column] == ids[column]:
            headers.append(parent)
            continue
        # Numeric subheaders are accepted solely under the literal memory
        # socket group, not as general model/value-derived column labels.
        child_key, parent_key = _header_label(child), labels[column]
        numeric_socket = parent_key in {"memorysocketsupport", "memorysocket"} and str(child).strip() in {"1", "2", "4"}
        if not numeric_socket and child_key not in _HEADER_LABELS:
            return table, None
        if "..." in str(child) or "…" in str(child):
            return table, None
        headers.append(f"{parent} / {child}")
    if len(set(" ".join(str(header).split()) for header in headers)) != width:
        return table, None
    # Every header span must be completely represented in the selected prefix.
    # This rejects partial rows and source grids with overlapping/missing cells.
    for cell_id, cell in evidence_cells.items():
        for row in header_rows[cell["row_index"]:cell["row_index"] + cell.get("rowspan", 1)]:
            if any(row["cell_ids"][column] != cell_id for column in range(cell["column_index"], cell["column_index"] + cell.get("colspan", 1))):
                return table, None
    original_id = table.get("original_table_id", table["table_id"])
    overlay = copy.deepcopy(table)
    overlay["original_table_id"] = original_id
    overlay["table_id"] = identity("k4-explicit-header-overlay", original_id, headers, depth)
    overlay["headers"] = headers
    overlay["header_rows"] = depth
    overlay["header_role"] = "literal_first_rows_recovered_not_semantically_approved"
    overlay["rows"] = overlay["rows"][depth:]
    overlay["row_count"] = len(overlay["rows"])
    overlay["recovered_header_context_rows"] = copy.deepcopy(header_rows)
    for cell in overlay["cells"]:
        if cell["cell_id"] in evidence_cells:
            cell["is_header"] = True
    repair = {"repair_id": identity("k4-explicit-header-repair", original_id, headers, depth),
              "source_sha256": table["source_sha256"], "document_id": table["document_id"],
              "document_version": table["document_version"], "source_table_id": original_id,
              "overlay_table_id": overlay["table_id"], "method": "strict_explicit_labels_and_exact_cell_spans:v1",
              "source_table_record_sha256": text_sha256(canonical_json(table)),
              "original_headers": table.get("headers", []), "recovered_headers": headers,
              "header_context_row_indices": [row["row_index"] for row in header_rows],
              "original_first_row": copy.deepcopy(first),
              "header_context_rows": copy.deepcopy(header_rows),
              "header_cells": [copy.deepcopy(cell) for cell in evidence_cells.values()],
              "source_regions": table.get("source_regions", []),
              "semantic_approval": False, "source_values_modified": False, **FLAGS}
    overlay["header_recovery_ref"] = {"repair_id": repair["repair_id"], "method": repair["method"]}
    return overlay, repair


def unique(values):
    return list({canonical_json(value): value for value in values}.values())


def _identity(document):
    return {key: document[key] for key in
            ("document_id", "document_version", "source_sha256")}


def _controls(controls, document):
    if not controls:
        return []
    if isinstance(controls, dict):
        if "decision" in controls:
            controls = [controls]
        else:
            controls = controls.get(document["source_sha256"], [])
            if isinstance(controls, dict):
                controls = [controls]
    return [control for control in controls
            if control.get("source_sha256", document["source_sha256"])
            == document["source_sha256"]]


def _source_blockers(table, document, controls):
    reasons = []
    regions = table.get("source_regions", [])
    for control in _controls(controls, document):
        if control.get("decision") == "exclude_entire_source_from_K4_content":
            reasons.append("source_content_excluded")
        if control.get("decision") == "page_scope_review_required":
            reviewed = set(control.get("reviewed_physical_pages", []))
            pages = {region.get("page_number") for region in regions}
            if not pages or None in pages or not pages.issubset(reviewed):
                reasons.append("source_page_scope_unreviewed")
    if document.get("parse_status") in {"no_body", "failed", "error"}:
        reasons.append("source_has_no_verified_body")
    if not regions:
        reasons.append("table_source_regions_missing")
    if any(region.get("source_sha256") != document["source_sha256"]
           for region in regions):
        reasons.append("table_source_identity_mismatch")
    if any(table.get(key) != document[key] for key in
           ("document_id", "document_version", "source_sha256")):
        reasons.append("table_document_identity_mismatch")
    return reasons


def _structure_errors(table):
    headers = table.get("headers", [])
    cells = table.get("cells", [])
    errors = []
    if not headers or not any(str(header).strip() for header in headers):
        errors.append("table_headers_unconfirmed")
    if table.get("column_count", len(headers)) != len(headers):
        errors.append("table_column_count_mismatch")
    cell_ids = [cell.get("cell_id") for cell in cells]
    if None in cell_ids or len(set(cell_ids)) != len(cell_ids):
        errors.append("table_cell_identity_invalid")
    for cell in cells:
        col = cell.get("column_index")
        span = cell.get("colspan", 1)
        row = cell.get("row_index")
        rowspan = cell.get("rowspan", 1)
        if not all(type(value) is int for value in (col, span, row, rowspan)):
            errors.append("table_span_invalid")
            break
        if col < 0 or row < 0 or span < 1 or rowspan < 1 or col + span > len(headers):
            errors.append("table_span_invalid")
            break
    indices = [row.get("row_index") for row in table.get("rows", [])]
    if any(type(value) is not int or value < 0 for value in indices) or len(set(indices)) != len(indices):
        errors.append("table_row_identity_invalid")
    return list(dict.fromkeys(errors))


def _row_errors(row, table, cells, notes):
    values, ids = row.get("values", []), row.get("cell_ids", [])
    errors = []
    if len(values) != len(table.get("headers", [])) or len(ids) != len(values):
        errors.append("table_row_column_mismatch")
        return errors
    if not any(str(value).strip() for value in values):
        errors.append("table_row_empty")
    for column, cell_id in enumerate(ids):
        cell = cells.get(cell_id)
        if cell is None:
            errors.append("table_row_cell_missing")
            continue
        if not cell.get("source_regions"):
            errors.append("table_cell_source_missing")
        if any(region.get("source_sha256") != table["source_sha256"]
               for region in cell.get("source_regions", [])):
            errors.append("table_cell_source_identity_mismatch")
        if not (cell["column_index"] <= column < cell["column_index"] + cell.get("colspan", 1)):
            errors.append("table_row_cell_column_mismatch")
        # Empty fields may legitimately inherit a spanning source cell. Such
        # inheritance is retained, never reinterpreted as a new source value.
        if " ".join(str(values[column]).split()) != " ".join(str(cell.get("text", "")).split()):
            errors.append("table_row_cell_text_mismatch")
    for note_id in row.get("note_ids", []) + row.get("context_note_ids", []):
        if note_id not in notes:
            errors.append("table_row_note_missing")
    return list(dict.fromkeys(errors))


def _scope(document, applicability):
    applicability = applicability or {}
    return {"source_title": document.get("title"),
            "source_title_status": document.get("title_source_status"),
            "source_url": document.get("source_url"),
            "source_query_context": document.get("source_query_context", {}),
            "source_version_label": document.get("source_version_label"),
            "identity_status": applicability.get("status", document.get("identity_status")),
            "candidate_subject_matches": applicability.get("matches", []),
            "subject_approved": False, "pcb_revision": None}


def _normal_header(header):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(header).lower())


def classify_table(table):
    """Recognize field schemas; no source values or units are inferred."""
    headers = [_normal_header(header) for header in table.get("headers", [])]
    hset = set(headers)
    if "downloadversion" in hset and "downloaddescription" in hset:
        return "bios_release_observation"
    if hset.intersection({"cpuno", "cpumodel", "processornumber"}) and hset.intersection(
            {"processor", "corename", "validatedsincebios", "result", "stepping"}):
        return "cpu_support_row_observation"
    if hset.intersection({"partno", "modulepn", "module", "partnumber"}) and any(
            "speed" in header or "socket" in header or "dimm" in header or
            "メモリ" in str(raw) or "内存" in str(raw)
            for header, raw in zip(headers, table.get("headers", []))):
        return "memory_qvl_row_observation"
    labels = " ".join([str(table.get("title", "")),
                       *[str(x) for x in table.get("section_path", [])],
                       *[str(x) for x in table.get("headers", [])]])
    if re.search(r"(?i)(?:output|watt|voltage|power|connector|PCI.?E|SATA|M\.2|DDR|DIMM|USB|供电|功率|电压|接口|插槽|内存)", labels):
        return "hardware_specification_row_observation"
    return None


def _disposition(document, table_id, kind, status, reasons, row_index=None,
                 chunk_ids=(), candidate_ids=()):
    input_id = table_id if kind == "table" else f"{table_id}:{row_index}"
    return {**_identity(document), "input_kind": kind, "input_id": input_id,
            "source_item_kind": kind, "source_item_id": input_id,
            "table_id": table_id, "row_index": row_index, "status": status,
            "reason_codes": list(dict.fromkeys(reasons)), "chunk_ids": list(chunk_ids),
            "candidate_ids": list(candidate_ids), **FLAGS}


def _table_context(table):
    texts = [str(table.get("title") or "")]
    texts += [str(value) for value in table.get("context_texts", [])]
    for note in table.get("notes", []):
        texts.append(str(note.get("text", note.get("content", ""))))
    return [text for text in texts if text.strip()]


def _chunk(table, document, selected, cells, scope):
    headers = table["headers"]
    header_cells = [cell for cell in table.get("cells", []) if cell.get("is_header")]
    ids = list(dict.fromkeys(cell_id for row in selected for cell_id in row["cell_ids"]))
    context = _table_context(table)
    # One field per line keeps literal pipes/newlines and repeated multi-level
    # headers unambiguous; originals remain in cells/rows with their geometry.
    body = ["\n".join(f"{header}: {value}" for header, value in zip(headers, row["values"]))
            for row in selected]
    content = "\n\n".join(context + ["\n".join(headers)] + body)
    regions = unique([*table.get("source_regions", []),
                      *[region for cell in header_cells for region in cell.get("source_regions", [])],
                      *[region for cell_id in ids for region in cells[cell_id].get("source_regions", [])],
                      *[region for note in table.get("notes", []) for region in note.get("source_regions", [])]])
    indices = [row["row_index"] for row in selected]
    embedding_text = "\n".join([str(x) for x in table.get("section_path", [])] + [content])
    table_id = table["table_id"]
    source_table_id = table.get("original_table_id", table_id)
    chunk_id = identity("k4-bulk-table-chunk", VERSION, document["document_version"], table_id,
                        indices, content, regions)
    return {**_identity(document), "chunk_id": chunk_id, "chunk_type": "table_rows",
            "table_id": table_id, "source_table_id": source_table_id,
            "selected_row_indices": indices, "row_range": [min(indices), max(indices)],
            "headers": headers, "header_cell_ids": [cell["cell_id"] for cell in header_cells],
            "cell_ids": ids, "note_ids": [note.get("note_id") for note in table.get("notes", [])],
            "notes": table.get("notes", []), "merged_cells": [
                {key: cell[key] for key in ("cell_id", "row_index", "column_index", "rowspan", "colspan") if key in cell}
                for cell in [*header_cells, *[cells[cell_id] for cell_id in ids]]
                if cell.get("rowspan", 1) > 1 or cell.get("colspan", 1) > 1],
            "section_path": table.get("section_path", []), "content": content,
            "header_recovery_ref": table.get("header_recovery_ref"),
            "content_sha256": text_sha256(content), "embedding_text": embedding_text,
            "embedding_text_sha256": text_sha256(embedding_text),
            "source_regions": regions, "applicability_scope": scope,
            "canonical_evidence_id": identity("k4-bulk-table-evidence", document["source_sha256"], source_table_id, indices),
            "source_independence_key": document["source_sha256"],
            "chunker_version": VERSION, "renderer_version": "complete-field-lines:v1",
            "token_count": token_estimate(embedding_text),
            "token_count_method": "cjk_codepoints_plus_non_cjk_utf8_quarters:v1:approximate",
            "oversize_complete_unit": token_estimate(embedding_text) > 800,
            "language_tag": table.get("language_detected", document.get("language_detected", "und")),
            "language_review_status": "pending", "review_status": "draft",
            "content_check_status": "source_bound_structural_candidate",
            "extraction_method": table.get("extraction_method", "unknown"), **FLAGS}


def _candidate(table, document, row, cells, chunk, scope, predicate):
    headers = table["headers"]
    counts = Counter(headers)
    fields = [{"header": header, "column_index": column, "raw_value": value,
               "cell_id": cell_id, "source_regions": cells[cell_id].get("source_regions", [])}
              for column, (header, value, cell_id) in enumerate(zip(headers, row["values"], row["cell_ids"]))]
    raw_fields = {(header if counts[header] == 1 else f"{header}[{column}]"): value
                  for column, (header, value) in enumerate(zip(headers, row["values"]))}
    blockers = ["semantic_review_pending", "exact_subject_identity_unapproved"]
    board_source = re.search(r"(?i)(?:motherboard|mainboard|主板)",
                             str(scope.get("source_title") or ""))
    if predicate in {"cpu_support_row_observation", "bios_release_observation", "memory_qvl_row_observation"} or board_source:
        blockers.append("board_revision_unconfirmed")
    if predicate == "memory_qvl_row_observation":
        blockers += ["qvl_test_scope_review_pending", "qvl_speed_units_not_inferred"]
    if predicate == "cpu_support_row_observation":
        blockers += ["exact_cpu_identity_unapproved", "minimum_bios_not_inferred_from_artifact"]
    context = canonical_json({key: scope.get(key) for key in
                              ("source_title", "source_query_context", "candidate_subject_matches")})
    description = " ".join(str(value) for header, value in raw_fields.items()
                           if "description" in _normal_header(header))
    if predicate == "bios_release_observation" and re.search(r"(?i)DDR\s*4", context) and re.search(r"(?i)DDR\s*5", description):
        blockers.append("source_ddr_generation_description_conflict")
    if "ocr" in str(table.get("extraction_method", "")).lower():
        blockers.append("ocr_values_require_original_visual_review")
    source_table_id = table.get("original_table_id", table["table_id"])
    regions = unique(region for field in fields for region in field["source_regions"])
    candidate_id = identity("k4-bulk-table-fact", VERSION, document["document_version"],
                            table["table_id"], row["row_index"], predicate, fields)
    return {**_identity(document), "candidate_id": candidate_id, "predicate": predicate,
            "subject_product_id": None, "object_product_id": None,
            "table_id": table["table_id"], "source_table_id": source_table_id,
            "row_index": row["row_index"], "chunk_ids": [chunk["chunk_id"]],
            "value": {"raw_fields": raw_fields, "fields": fields, "minimum_bios": None,
                      "numeric_fields": {}},
            "conditions": {"source_scope": scope, "source_condition_texts": _table_context(table),
                           "note_ids": row.get("note_ids", []),
                           "context_note_ids": row.get("context_note_ids", []),
                           "headers": headers},
            "evidence": {"table_id": table["table_id"], "source_table_id": source_table_id,
                         "row_index": row["row_index"], "cell_ids": row["cell_ids"]},
            "source_regions": regions, "review_status": "candidate",
            "adoption_status": "blocked_pending_review", "blockers": blockers,
            "extraction_method": table.get("extraction_method", "unknown"),
            "extractor_version": VERSION, "source_independence_key": document["source_sha256"], **FLAGS}


def process_table(table, document, applicability=None, controls=None):
    """Return a bounded single-table result, including every input row status."""
    result = {"chunks": [], "candidates": [], "dispositions": [], "issues": []}
    table_id = table.get("original_table_id", table["table_id"])
    reasons = _source_blockers(table, document, controls) + _structure_errors(table)
    rows = table.get("rows", [])
    header_context = table.get("recovered_header_context_rows", [])
    if reasons:
        status = "excluded" if "source_content_excluded" in reasons else "blocked"
        result["dispositions"].append(_disposition(document, table_id, "table", status, reasons))
        result["dispositions"] += [_disposition(document, table_id, "table_row", status, reasons, row.get("row_index")) for row in rows]
        result["dispositions"] += [_disposition(document, table_id, "table_row", status, reasons, row.get("row_index")) for row in header_context]
        result["issues"].append({**_identity(document), "table_id": table_id, "reason_codes": reasons,
                                 "source_regions": table.get("source_regions", []), "severity": "blocking", **FLAGS})
        return result
    cells = {cell["cell_id"]: cell for cell in table.get("cells", [])}
    notes = {note.get("note_id"): note for note in table.get("notes", [])}
    valid_rows, blocked = [], []
    for row in rows:
        errors = _row_errors(row, table, cells, notes)
        if errors:
            blocked.append(row)
            result["dispositions"].append(_disposition(document, table_id, "table_row", "blocked", errors, row["row_index"]))
            result["issues"].append({**_identity(document), "table_id": table_id, "row_index": row["row_index"],
                                     "reason_codes": errors, "severity": "blocking", **FLAGS})
        else:
            valid_rows.append(row)
    scope, predicate = _scope(document, applicability), classify_table(table)
    # Split only between full rows. Repeating all source notes is conservative:
    # unconfirmed note ownership cannot silently drop a condition.
    context_tokens = token_estimate("\n".join(_table_context(table) + table["headers"]))
    groups, group, tokens = [], [], context_tokens
    for row in valid_rows:
        size = token_estimate("\n".join(f"{h}: {v}" for h, v in zip(table["headers"], row["values"])))
        if group and tokens + size > 800:
            groups.append(group)
            group, tokens = [], context_tokens
        group.append(row)
        tokens += size
    if group:
        groups.append(group)
    for group in groups:
        chunk = _chunk(table, document, group, cells, scope)
        result["chunks"].append(chunk)
        for row in group:
            candidates = [_candidate(table, document, row, cells, chunk, scope, predicate)] if predicate else []
            result["candidates"].extend(candidates)
            for candidate in candidates:
                if "source_ddr_generation_description_conflict" in candidate["blockers"]:
                    result["issues"].append({**_identity(document), "table_id": table_id,
                        "row_index": row["row_index"], "reason_codes": ["source_ddr_generation_description_conflict"],
                        "candidate_ids": [candidate["candidate_id"]], "severity": "conflict",
                        "source_regions": candidate["source_regions"], "resolution": "unresolved_source_description_preserved", **FLAGS})
            result["dispositions"].append(_disposition(document, table_id, "table_row", "prepared_candidate",
                ["semantic_review_pending"], row["row_index"], [chunk["chunk_id"]], [item["candidate_id"] for item in candidates]))
    result["dispositions"].append(_disposition(document, table_id, "table",
        "partial_candidate" if blocked else "prepared_candidate" if valid_rows else "empty",
        ["some_rows_blocked"] if blocked else ["semantic_review_pending"],
        chunk_ids=[item["chunk_id"] for item in result["chunks"]],
        candidate_ids=[item["candidate_id"] for item in result["candidates"]]))
    result["dispositions"] += [_disposition(document, table_id, "table_row", "header_context",
        ["explicit_source_header_recovered"], row["row_index"],
        chunk_ids=[item["chunk_id"] for item in result["chunks"]]) for row in header_context]
    return result
