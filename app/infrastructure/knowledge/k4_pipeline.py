"""Source-reviewed K4 excerpts and typed candidates, never approvals or publication."""
from collections import Counter, defaultdict
from pathlib import Path
import copy
import json
import re
import time
import uuid

from .contracts import (SourceRegion, canonical_json, chunk_linkage, file_sha256,
                        identity, source_path, text_sha256, token_estimate)
from .k3_pipeline import rows, save, write_jsonl
from .pipeline import _render_table_rows

VERSION = "oria.knowledge.k4.first:v1"
CHUNKER = "reviewed-semantic-units-complete-rows:k4.1"
PREDICATES = {
    "cpu_support_listed", "bios_artifact_reference", "bios_release_observation",
    "memory_configuration", "memory_installation", "memory_installation_guidance",
    "memory_qvl_observation", "display_output_condition", "storage_interface",
    "slot_sharing", "slot_mode_observation", "interface_configuration",
    "psu_12v_output", "psu_rated_dc_output", "psu_connector_quantity",
    "modular_cable_guidance", "installation_guidance", "source_condition_observation",
    "onboard_display_condition", "storage_slot_configuration", "front_panel_usb_connector",
    "dram_installation_precaution", "memory_population_example", "psu_connector_inventory",
}


def normalized(text):
    return " ".join(str(text).split())


def unique(values):
    return list({canonical_json(x): x for x in values}.values())


class SourceReader:
    """Read literals from immutable files; visual transcriptions remain explicit."""
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.cache = {}
        self.files = {}
        self.assertions = []

    def path(self, document):
        path = source_path(self.root, document["source_path"])
        key = document["source_path"]
        if key not in self.files:
            self.files[key] = file_sha256(path)
        if self.files[key] != document["source_sha256"]:
            raise ValueError("Source bytes changed")
        return path

    def text(self, document, region):
        region = SourceRegion.model_validate(region).model_dump(exclude_none=True)
        if region["source_sha256"] != document["source_sha256"]:
            raise ValueError("Locator uses a different source")
        path = self.path(document)
        space = region["coordinate_space"]
        key = (str(path), space, region.get("page_number"))
        if space == "json_pointer":
            if key not in self.cache:
                self.cache[key] = json.loads(path.read_text(encoding="utf-8-sig"))
            value = self.cache[key]
            expression = region["json_pointer"]
            for part in expression[1:].split("/") if expression else []:
                if re.search(r"~(?![01])", part):
                    raise ValueError("Malformed JSON pointer escape")
                part = part.replace("~1", "/").replace("~0", "~")
                if isinstance(value, list):
                    if not re.fullmatch(r"0|[1-9][0-9]*", part):
                        raise ValueError("Invalid JSON array index")
                    value = value[int(part)]
                else:
                    value = value[part]
            if region.get("transform", {}).get("embedded_html_xpath"):
                from lxml import html
                tree = html.document_fromstring(value).getroottree()
                nodes = tree.xpath(region["transform"]["embedded_html_xpath"])
                if not nodes:
                    raise ValueError("Embedded source anchor missing")
                return " ".join(" ".join(n.itertext()) for n in nodes)
            return value if isinstance(value, str) else canonical_json(value)
        if space == "html_dom":
            from lxml import html
            if key not in self.cache:
                self.cache[key] = html.document_fromstring(path.read_bytes(), parser=html.HTMLParser(encoding="utf-8", no_network=True)).getroottree()
            nodes = self.cache[key].xpath(region["xpath"])
            if not nodes:
                raise ValueError("Source DOM anchor missing")
            return " ".join(" ".join(n.itertext()) for n in nodes)
        if space == "cropbox_rotated_display":
            if key not in self.cache:
                import pypdfium2 as pdfium
                with pdfium.PdfDocument(str(path)) as pdf:
                    if region["page_index"] >= len(pdf):
                        raise ValueError("Source physical page missing")
                    page = pdf[region["page_index"]]
                    try:
                        width, height = page.get_size()
                        if abs(width-region["page_width"]) > .1 or abs(height-region["page_height"]) > .1:
                            raise ValueError("Source page dimensions differ")
                        textpage = page.get_textpage()
                        try:
                            self.cache[key] = textpage.get_text_range()
                        finally:
                            textpage.close()
                    finally:
                        page.close()
            return self.cache[key]
        raise ValueError("Unsupported first-batch source form")

    def check_quote(self, document, quote, visual_evidence=()):
        text = quote.get("quoted_original", quote.get("text", ""))
        regions = quote.get("source_regions", [])
        if not text or not regions:
            raise ValueError("Literal quote or locator missing")
        actual = [self.text(document, r) for r in regions]
        present = normalized(text) in normalized("\n".join(actual))
        if not present and not visual_evidence:
            raise ValueError("Literal quote not found in actual source")
        for artifact in visual_evidence:
            if file_sha256(source_path(self.root, artifact["path"])) != artifact["sha256"]:
                raise ValueError("Visual review artifact changed")
        record = {"source_sha256": document["source_sha256"], "quoted_original": text,
                  "source_regions": regions, "check": "literal_present_whitespace_only" if present else "explicit_reviewed_visual_transcription",
                  "native_literal_present": present, "visual_review_evidence": list(visual_evidence),
                  "semantic_approval": False}
        self.assertions.append(record)
        return record


def chunk_record(document, unit, content, regions, linkage):
    payload = {"document_id": document["document_id"], "document_version": document["document_version"],
               "chunk_type": unit["unit_type"], "content": content, "source_regions": unique(regions),
               "section_path": unit.get("section_path", []), "chunker_version": CHUNKER}
    chunk_id = str(uuid.uuid5(uuid.NAMESPACE_URL, canonical_json(("knowledge-chunk", payload))))
    model = unit.get("scope", {}).get("model")
    context = "\n".join(x for x in [" / ".join(payload["section_path"]), model, content] if x)
    record = {**payload, "chunk_id": chunk_id, "source_sha256": document["source_sha256"],
              "content_sha256": text_sha256(content), "embedding_text": context,
              "embedding_text_sha256": text_sha256(context), "renderer_version": "explicit-original-fields:k4.1",
              "token_count": token_estimate(context), "token_count_method": "cjk_codepoints_plus_non_cjk_utf8_quarters:v1:approximate",
              "language_tag": unit.get("language", "und"), "language_review_status": "selected_source_region_reviewed",
              "languages_present": unit.get("languages_present", [unit.get("language", "und")]),
              "applicability_scope": unit.get("scope", {}), "source_review_id": unit["unit_id"],
              "source_review_ref": unit["source_review_ref"], "unit_selection_sha256": text_sha256(canonical_json(unit)),
              "canonical_evidence_id": identity("k4-evidence", document["source_sha256"], unique(regions)),
              "source_independence_key": document["source_sha256"], "review_status": "draft",
              "content_check_status": "selected_source_content_checked", "facts_approved": False,
              "eligible_for_import": False, "eligible_for_online": False, "eligible_for_rule_use": False,
              "extraction_method": unit.get("extraction_method", "native_reviewed"), **linkage}
    record["oversize_complete_unit"] = record["token_count"] > 800
    record["linkage_sha256"] = text_sha256(canonical_json(chunk_linkage(record)))
    return record


def validate_candidate(candidate):
    if candidate["predicate"] not in PREDICATES:
        raise ValueError("Unknown fact predicate")
    if candidate.get("review_status") != "candidate" or any(candidate.get(k) is not False for k in ["facts_approved", "eligible_for_import", "eligible_for_online", "eligible_for_rule_use"]):
        raise ValueError("Offline candidates cannot approve themselves")
    if not candidate.get("source_regions") or not candidate.get("chunk_ids"):
        raise ValueError("Fact lacks source or chunk evidence")
    fields = candidate["value"].get("raw_fields", {})
    required = {"cpu_support_listed": "cpu_model", "bios_artifact_reference": "artifact_reference",
                "bios_release_observation": "bios_version", "slot_sharing": "trigger_connector"}
    if candidate["predicate"] in required and not fields.get(required[candidate["predicate"]]):
        raise ValueError("Typed fact required field missing")
    if candidate["predicate"] in {"cpu_support_listed", "bios_artifact_reference"} and candidate["value"].get("minimum_bios") is not None:
        raise ValueError("Download artifacts cannot establish minimum BIOS")
    if candidate["predicate"].startswith("psu_") and candidate.get("unit") not in {None, "W", "count"}:
        raise ValueError("Wrong power unit")
    canonical_json(candidate)


def make_candidate(document, unit, rule, raw_fields, evidence, chunks, *, row_index=None, numeric_fields=None):
    predicate = rule["predicate"]
    blockers = sorted(set([*unit.get("blockers", []), *rule.get("blockers", [])]))
    scope = copy.deepcopy(unit.get("scope", {}))
    if scope.get("model") and scope.get("pcb_revision") is None:
        blockers = sorted(set([*blockers, "pcb_revision_not_confirmed_for_formal_adoption"]))
    value = {"raw_fields": raw_fields, "source_text": rule.get("source_quote")}
    if numeric_fields:
        value["numeric_fields"] = numeric_fields
    if predicate in {"cpu_support_listed", "bios_artifact_reference"}:
        value["minimum_bios"] = None
        value["observation_kind"] = "listed_record_only" if predicate == "cpu_support_listed" else "download_reference_not_minimum_version"
    condition_texts = rule.get("condition_texts", [])
    semantic = {"document_id": document["document_id"], "document_version": document["document_version"],
                "unit_id": unit["unit_id"], "predicate": predicate, "scope": scope, "value": value,
                "conditions": {"source_condition_texts": condition_texts, "source_scope": scope,
                               "reviewed_source_conditions": rule.get("conditions", {})},
                "evidence": evidence, "row_index": row_index}
    fact = {**semantic, "candidate_id": identity("k4-fact-candidate", semantic),
            "subject_product_id": scope.get("subject_product_id"), "object_product_id": None,
            "source_sha256": document["source_sha256"], "source_regions": evidence["source_regions"],
            "chunk_ids": [c["chunk_id"] for c in chunks], "source_review_ref": unit["source_review_ref"],
            "unit": rule.get("unit"), "extraction_version": VERSION,
            "extraction_method": "reviewed_field_mapping_from_source_cells" if row_index is not None else "reviewed_literal_clause_candidate",
            "source_check_status": "selected_original_values_checked", "review_status": "candidate",
            "blockers": blockers, "adoption_status": "blocked_pending_review" if blockers else "pending_approval",
            "facts_approved": False, "eligible_for_import": False, "eligible_for_online": False, "eligible_for_rule_use": False}
    validate_candidate(fact)
    return fact


def prepare(root, batch, selection, output=None):
    root, batch = Path(root).resolve(), Path(batch).resolve()
    if not batch.is_relative_to(root/"data/knowledge/batches"):
        raise ValueError("K4 batch must be in knowledge workspace")
    output = Path(output).resolve() if output else batch/"prepared"
    if not output.is_relative_to(batch) or (output.exists() and any(output.iterdir())):
        raise ValueError("K4 output must be a fresh directory inside this batch")
    units = list(rows(selection))
    if len({x["unit_id"] for x in units}) != len(units):
        raise ValueError("Duplicate selection identity")
    basis = json.loads((batch/"metadata/execution-basis.json").read_text(encoding="utf-8"))
    for frozen in basis["inputs"]:
        if file_sha256(source_path(root, frozen["path"])) != frozen["sha256"]:
            raise ValueError("Frozen K3 input changed")
    k3 = root/"data/knowledge/batches/k3-cleaning-matching-20261025"
    docs = {x["source_sha256"]: x for x in rows(k3/"prepared/documents.jsonl")}
    controls = {x["source_sha256"]: x for x in rows(k3/"prepared/source-content-controls.jsonl")}
    selected_sources = {u["source_sha256"] for u in units}
    capture_observations = defaultdict(list)
    tasks_path = k3/"metadata/plan/parse-tasks.jsonl"
    for task in rows(tasks_path) if tasks_path.exists() else []:
        if task["source_sha256"] not in selected_sources:
            continue
        for context in task["contexts"]:
            metadata = context.get("original_metadata", {})
            if captured := metadata.get("retrieved_at_utc"):
                capture_observations[task["source_sha256"]].append(captured)
    ocr_tables_by_sha = defaultdict(list)
    ocr_results = k3/"reports/ocr-results.jsonl"
    for observation in rows(ocr_results) if ocr_results.exists() else []:
        if observation.get("status") == "ocr_candidate_pending_review":
            ocr_tables_by_sha[observation["source_sha256"]].append(k3/observation["operation_dir"]/"tables.jsonl")
    selected_docs = {}; reader = SourceReader(root)
    out = defaultdict(list); started = time.perf_counter(); source_cache = {}
    for unit in units:
        unit_started = time.perf_counter()
        staged_lengths = {name: len(out[name]) for name in ["repair-overlays", "reviewed-tables", "conflicts"]}
        document = copy.deepcopy(docs[unit["source_sha256"]])
        if unit["source_path"] != document["source_path"]:
            raise ValueError("Selection path differs from frozen source")
        reader.path(document)
        selected_docs[document["document_id"]] = document
        try:
            control = controls.get(unit["source_sha256"], {})
            if control.get("decision") == "exclude_entire_source_from_K4_content":
                raise ValueError("Source excluded by K3 content control")
            if control.get("decision") == "page_scope_review_required" and unit.get("page_scope_reviewed") is not True:
                raise ValueError("Mixed source requires explicit selected-page scope review")
            review = unit["source_review_ref"]
            if file_sha256(source_path(root, review["file"])) != review["sha256"]:
                raise ValueError("Source review changed after selection freeze")
            if document["parse_status"] in {"no_body", "parse_failed"}:
                raise ValueError("No reliable source body")
            if unit.get("content_review_status", "").startswith("blocked") or unit.get("status") == "blocked":
                raise ValueError("Source unit explicitly blocked by reviewer")
            quotes = unit.get("quotes", unit.get("source_quotes", []))
            visual_evidence = unit.get("visual_review_evidence", [])
            for quote in [*unit.get("scope", {}).get("scope_evidence", []), *quotes]:
                reader.check_quote(document, quote, visual_evidence)
            if unit["source_sha256"] not in source_cache:
                folder = k3/"prepared/documents"/unit["source_sha256"]
                checkpoint = json.loads((folder/"checkpoint.json").read_text(encoding="utf-8"))
                for artifact in checkpoint["files"]:
                    if artifact["file"] in {"elements.jsonl", "tables.jsonl"} and file_sha256(folder/artifact["file"]) != artifact["sha256"]:
                        raise ValueError("Native K3 source cache changed")
                source_cache[unit["source_sha256"]] = {
                    "elements": {x["element_id"]: x for x in rows(folder/"elements.jsonl")},
                    "tables": {x["table_id"]: x for x in rows(folder/"tables.jsonl")}}
                for ocr_tables in ocr_tables_by_sha.get(unit["source_sha256"], []):
                    for table in rows(ocr_tables):
                        source_cache[unit["source_sha256"]]["tables"][table["table_id"]] = table
            source = source_cache[unit["source_sha256"]]; selector = unit["selector"]
            context_quotes = unit.get("context_quotes", [])
            for quote in context_quotes:
                reader.check_quote(document, quote, visual_evidence)
            context = [q.get("quoted_original", q.get("text", "")) for q in context_quotes]
            chunks = []; facts = []
            if unit["unit_type"] == "table_rows":
                if selector.get("overlay_table_path"):
                    overlay_path = source_path(root, selector["overlay_table_path"])
                    if file_sha256(overlay_path) != selector["overlay_sha256"]:
                        raise ValueError("Repair overlay changed")
                    overlay = json.loads(overlay_path.read_text(encoding="utf-8"))
                    table = overlay.get("table", overlay)
                    table_source = table.get("source_sha256", table["source_regions"][0]["source_sha256"])
                    if table_source != document["source_sha256"]:
                        raise ValueError("Repair overlay source differs")
                    out["repair-overlays"].append({"unit_id": unit["unit_id"], "path": selector["overlay_table_path"], "sha256": selector["overlay_sha256"], "source_table_id": selector["table_id"]})
                else:
                    table = copy.deepcopy(source["tables"][selector["table_id"]])
                selected = [next(r for r in table["rows"] if r["row_index"] == i) for i in selector["row_indices"]]
                if len(set(selector["row_indices"])) != len(selected) or selector["row_indices"] != sorted(selector["row_indices"]):
                    raise ValueError("Rows must be unique and ordered")
                review_table = unit.get("table_review", {})
                if review_table.get("headers"):
                    if len(review_table["headers"]) != table["column_count"]:
                        raise ValueError("Reviewed header width differs")
                    table["headers"] = review_table["headers"]
                for index in selector.get("header_grid_rows", []):
                    table["headers"] = next(r["values"] for r in table["rows"] if r["row_index"] == index)
                header_text = " | ".join(table["headers"])
                cells = {x["cell_id"]: x for x in table["cells"]}
                note_ids = unit.get("note_ids", [])
                if selector.get("overlay_table_path"):
                    note_ids = unique([*note_ids, *[key for row in selected for key in row.get("note_ids", [])]])
                selected_notes = [note for note in table.get("notes", []) if note["note_id"] in note_ids]
                for note in selected_notes:
                    reader.check_quote(document, {"text": note["text"], "source_regions": note["source_regions"]}, visual_evidence)
                note_text = [note["text"] for note in selected_notes]
                # Keep complete rows, including spans; the small first-batch units are semantic groups.
                rendered, merged = _render_table_rows(table, selected)
                content = "\n".join([*unit.get("section_path", []), header_text, rendered, *note_text, *context]).strip()
                source_sequence = "\n".join([*[str(v) for row in selected for v in row["values"]], *note_text, *context])
                cell_ids = unique([cid for row in selected for cid in row["cell_ids"]])
                for cid in cell_ids:
                    cell = cells[cid]
                    for region in cell["source_regions"]:
                        if region["coordinate_space"] == "json_pointer" and not region.get("transform"):
                            actual = reader.text(document, region)
                            if normalized(cell["text"]) != normalized(actual):
                                raise ValueError("JSON source cell literal differs from original scalar")
                regions = unique([*table.get("header_source", []), *[r for cid in cell_ids for r in cells[cid]["source_regions"]],
                                  *[r for q in context_quotes for r in q["source_regions"]],
                                  *[r for note in selected_notes for r in note["source_regions"]]])
                if not regions:
                    regions = table["source_regions"]
                linkage = {"table_id": table["table_id"], "source_table_id": selector["table_id"],
                           "row_range": [selected[0]["row_index"]+1, selected[-1]["row_index"]+1],
                           "selected_row_indices": selector["row_indices"], "cell_ids": cell_ids,
                           "headers": table["headers"], "merged_cells": merged, "note_ids": note_ids,
                           "source_condition_texts": [*note_text, *context], "table_text_renderer_version": "explicit-shared-cell:k1.1"}
                chunks.append(chunk_record(document, unit, content, regions, linkage))
                out["reviewed-tables"].append({"unit_id": unit["unit_id"], "source_table_id": selector["table_id"],
                    "table_id": table["table_id"], "headers": table["headers"], "selected_rows": selected,
                    "cells": [cells[cid] for cid in cell_ids], "merged_cells": merged, "source_regions": regions})
                for rule in unit.get("fact_rules", []):
                    if rule.get("field_columns"):
                        for row in selected:
                            fields = {role: row["values"][column] for role, column in rule["field_columns"].items()}
                            evidence = {"table_id": table["table_id"], "source_table_id": selector["table_id"],
                                "row_index": row["row_index"], "cell_ids": row["cell_ids"],
                                "source_regions": unique([r for cid in row["cell_ids"] for r in cells[cid]["source_regions"]])}
                            facts.append(make_candidate(document, unit, rule, fields, evidence, chunks, row_index=row["row_index"]))
                    elif rule.get("value_bindings"):
                        fields = {}; numbers = {}; bound_ids = []
                        for binding in rule["value_bindings"]:
                            cid = binding["cell_id"]
                            if cid not in cell_ids:
                                raise ValueError("Power value binding outside selected complete rows")
                            text = cells[cid]["text"]; target = binding["target"]
                            fields[target] = text; bound_ids.append(cid)
                            if binding.get("parse") == "number_with_unit":
                                number = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(W|A)\s*", text)
                                if not number or number[2] != binding["expected_source_unit"]:
                                    raise ValueError("Power numeric binding lacks expected original unit")
                                raw_number = float(number[1])
                                if raw_number <= 0:
                                    raise ValueError("Rated power/current cannot adopt a missing or zero budget")
                                numbers[target] = {"value": int(raw_number) if raw_number.is_integer() else raw_number, "unit": number[2]}
                        evidence = {**linkage, "source_regions": unique([r for cid in bound_ids for r in cells[cid]["source_regions"]]),
                                    "binding_cell_ids": bound_ids, "value_bindings": rule["value_bindings"]}
                        facts.append(make_candidate(document, unit, rule, fields, evidence, chunks, numeric_fields=numbers))
                    else:
                        fields = rule.get("fields", {})
                        self_text = rule.get("source_quote", "")
                        if self_text and normalized(self_text) not in normalized(content) and normalized(self_text) not in normalized(source_sequence):
                            raise ValueError("Fact source clause is outside selected complete rows")
                        check_fields_in_content(fields, content)
                        facts.append(make_candidate(document, unit, rule, fields, {**linkage, "source_regions": regions}, chunks))
            else:
                elements = [source["elements"][key] for key in selector.get("element_ids", [])]
                if elements:
                    content = "\n".join(e["text"] for e in elements)
                    regions = [r for e in elements for r in e["source_regions"]]
                else:
                    excerpt = selector.get("literal_quote", unit.get("literal_quote"))
                    regions = unit.get("source_regions", [])
                    reader.check_quote(document, {"quoted_original": excerpt, "source_regions": regions}, visual_evidence)
                    content = excerpt
                content = "\n".join([content, *context]).strip()
                chunks.append(chunk_record(document, unit, content, [*regions, *[r for q in context_quotes for r in q["source_regions"]]],
                    {"element_ids": selector.get("element_ids", []), "source_condition_texts": context}))
                for rule in unit.get("fact_rules", []):
                    quote = rule.get("source_quote", "")
                    if quote and normalized(quote) not in normalized(content):
                        raise ValueError("Fact clause outside original excerpt")
                    check_fields_in_content(rule.get("fields", {}), content)
                    facts.append(make_candidate(document, unit, rule, rule.get("fields", {}), {"element_ids": selector.get("element_ids", []), "source_regions": regions}, chunks))
            for rule in unit.get("fact_rules", []):
                for condition in rule.get("condition_texts", []):
                    if normalized(condition) not in normalized(content):
                        raise ValueError("Condition or footnote omitted from chunk")
            for conflict in unit.get("potential_conflicts", []):
                out["conflicts"].append({"unit_id": unit["unit_id"], "source_sha256": document["source_sha256"],
                    "detail": conflict, "status": "unresolved", "auto_resolution": False,
                    "candidate_ids": [f["candidate_id"] for f in facts if conflict.get("row_index") is None or f.get("row_index") == conflict["row_index"]]})
            out["chunks"].extend(chunks); out["fact-candidates"].extend(facts)
            for chunk in chunks:
                out["language-annotations"].append({"id": identity("k4-language", chunk["chunk_id"], chunk["content_sha256"], unit.get("language")),
                    "document_id": document["document_id"], "annotation_target": "chunk", "chunk_id": chunk["chunk_id"],
                    "target_content_sha256": chunk["content_sha256"], "primary_language": chunk["language_tag"],
                    "languages_present": chunk["languages_present"], "method": "selected_original_region_review",
                    "review_status": "selected_region_checked", "review_evidence_ref": unit["source_review_ref"]})
            out["reviewed-units"].append({**unit, "processing_status": "prepared_candidate", "chunk_ids": [c["chunk_id"] for c in chunks], "candidate_ids": [f["candidate_id"] for f in facts]})
        except (ValueError, KeyError, IndexError, StopIteration) as error:
            for name, length in staged_lengths.items():
                del out[name][length:]
            out["reviewed-units"].append({**unit, "processing_status": "blocked", "reason": str(error), "chunk_ids": [], "candidate_ids": []})
            out["issues"].append({"unit_id": unit["unit_id"], "source_sha256": unit["source_sha256"], "stage": "K3_repair_or_K4_scope_review", "reason": str(error), "status": "pending"})
        out["timing"].append({"unit_id": unit["unit_id"], "wall_seconds": round(time.perf_counter()-unit_started, 6)})
    for doc_id, document in sorted(selected_docs.items()):
        captures = sorted(set(capture_observations[document["source_sha256"]]))
        logical_source = document.get("source_url") or identity("unresolved-logical-source", document.get("source_context_record_ids", []))
        document.update(document_key="official-source:"+logical_source, version=document["document_version"],
                        captured_at=captures[0] if captures else None, source_capture_observations=captures,
                        published_at=None, publication_time_not_inferred_from_capture=True,
                        document_kind="manufacturer_reference", status="draft", review_status="draft",
                        publication_state="not_published", k4_review_scope="selected_regions_only",
                        facts_approved=False, eligible_for_import=False)
        out["documents"].append(document)
    chunk_index = Counter()
    for chunk in out["chunks"]:
        chunk["chunk_index"] = chunk_index[chunk["document_id"]]; chunk_index[chunk["document_id"]] += 1
    if len({c["chunk_id"] for c in out["chunks"]}) != len(out["chunks"]):
        raise ValueError("Duplicate semantic chunk identity")
    out["source-assertions"] = reader.assertions
    output.mkdir(parents=True, exist_ok=True)
    for name in ["documents", "reviewed-units", "reviewed-tables", "chunks", "fact-candidates", "issues", "conflicts", "source-assertions", "language-annotations", "repair-overlays"]:
        write_jsonl(output/(name+".jsonl"), out[name])
    save(output/"timing.json", {"units": out["timing"], "wall_seconds": round(time.perf_counter()-started, 6)})
    summary = {"pipeline_version": VERSION, "chunker_version": CHUNKER, "selection_units": len(units),
        "source_documents": len(out["documents"]), "unit_statuses": dict(Counter(u["processing_status"] for u in out["reviewed-units"])),
        "selected_domains": dict(Counter(u["domain"] for u in units)), "chunks": len(out["chunks"]),
        "chunk_types": dict(Counter(c["chunk_type"] for c in out["chunks"])),
        "fact_candidates": len(out["fact-candidates"]), "predicates": dict(Counter(f["predicate"] for f in out["fact-candidates"])),
        "candidate_adoption_statuses": dict(Counter(f["adoption_status"] for f in out["fact-candidates"])),
        "conflicts": len(out["conflicts"]), "repair_overlays": len(out["repair-overlays"]),
        "facts_approved": 0, "database_connections": 0, "embedding_calls": 0, "network_calls": 0,
        "new_OCR_calls": 0, "scope": "K4 selected source excerpts and candidates only; no rule use, import or publication"}
    save(output/"summary.json", summary)
    return summary


def check_fields_in_content(value, content):
    if isinstance(value, dict):
        for item in value.values():
            check_fields_in_content(item, content)
    elif isinstance(value, list):
        for item in value:
            check_fields_in_content(item, content)
    elif value is not None:
        if isinstance(value, bool) or normalized(str(value)) not in normalized(content):
            raise ValueError("Fact value is not a literal in the reviewed source unit")
