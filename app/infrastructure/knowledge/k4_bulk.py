"""Full-corpus offline K4 orchestration; no database or model clients."""
from collections import Counter, defaultdict, OrderedDict
from contextlib import ExitStack
from datetime import datetime, timezone
import copy
import gzip
import io
import json
from pathlib import Path
import time

from .contracts import canonical_json, chunk_linkage, file_sha256, text_sha256
from .k3_pipeline import rows, save

VERSION = "oria.knowledge.k4.full:v1"
FIRST = "data/knowledge/batches/k4-first-content-facts-20261025"
K3 = "data/knowledge/batches/k3-cleaning-matching-20261025"
OUTPUTS = ("documents", "chunks", "fact-candidates", "dispositions", "issues", "repair-overlays", "content-role-overlays", "text-correction-overlays")


def annotate_content_roles(root, document, elements):
    """Exclude only actual DOM UI ancestors or explicitly source-reviewed menus."""
    if document.get("format") != "html":
        return []
    from lxml import html
    raw = (root / document["source_path"]).read_bytes()
    if raw.startswith(b"\x1f\x8b\x08"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError("HTML decoding exceeds K3 bound")
    tree = html.document_fromstring(raw, parser=html.HTMLParser(encoding="utf-8", no_network=True)).getroottree()
    overlays = []
    for element in elements:
        for region in element.get("source_regions", []):
            if region.get("coordinate_space") != "html_dom":
                continue
            nodes = tree.xpath(region["xpath"])
            for node in nodes:
                ancestors = [node, *node.iterancestors()]
                for ancestor in ancestors:
                    tag = str(ancestor.tag).lower()
                    class_tokens = set(ancestor.get("class", "").lower().split())
                    reason = None
                    if tag in {"nav", "form", "button", "input", "select", "option", "script", "style", "footer"}:
                        reason = "actual_dom_ui_ancestor:" + tag
                    elif ancestor.get("role") in {"navigation", "dialog", "menu"}:
                        reason = "actual_dom_ui_role:" + ancestor.get("role")
                    elif class_tokens.intersection({"modal-mask", "modal-email", "modal-body"}) or ancestor.get("id") == "MailPopup":
                        reason = "actual_dom_email_modal"
                    elif (document["source_sha256"] == "5efb8dc55b317546bb58d26835d3681434db037bc7398da3c546bdf46ba0c4e5"
                          and ancestor.get("id") == "featuredcontent-0ff07e9e45"):
                        reason = "source_reviewed_navigation_resource_directory"
                    if reason:
                        proof = {"source_sha256": document["source_sha256"], "xpath": region["xpath"],
                                 "ancestor_xpath": tree.getpath(ancestor), "ancestor_tag": tag,
                                 "ancestor_id": ancestor.get("id"), "ancestor_class": ancestor.get("class"),
                                 "policy_version": "actual-dom-ui-and-reviewed-resource-directory:v1"}
                        element["k4_content_role"] = {"role": "chrome", "reason_code": reason, "evidence": proof}
                        overlays.append({"document_id": document["document_id"], "document_version": document["document_version"],
                                         "source_sha256": document["source_sha256"], "element_id": element["element_id"],
                                         **element["k4_content_role"], "original_modified": False})
                        break
                if "k4_content_role" in element:
                    break
            if "k4_content_role" in element:
                break
    return overlays


def apply_text_corrections(root, document, elements, corrections):
    applied = []
    for element in elements:
        correction = corrections.get(element["element_id"])
        if not correction:
            continue
        if any(correction[key] != document[key] for key in ("document_id", "document_version", "source_sha256")):
            raise ValueError("Text correction source identity mismatch")
        if (correction.get("review_status") != "root_visual_confirmed_not_fact_approval"
                or element["text"] != correction["raw_text"]
                or text_sha256(element["text"]) != correction["original_raw_text_sha256"]):
            raise ValueError("Text correction no longer matches the reviewed raw element")
        evidence = correction["visual_evidence"]
        if file_sha256(root / evidence["path"]) != evidence["sha256"]:
            raise ValueError("Text correction visual evidence changed")
        element["text_original_k3"] = element["text"]
        element["text"] = correction["corrected_text"]
        element["k4_text_correction"] = correction
        applied.append(correction)
    return applied


def freeze(root, batch):
    root, batch = Path(root).resolve(), Path(batch).resolve()
    if not batch.is_relative_to(root / "data/knowledge/batches"):
        raise ValueError("Batch must be within knowledge batches")
    target = batch / "metadata/execution-basis.json"
    if target.exists():
        basis = json.loads(target.read_text(encoding="utf-8"))
        for entry in basis["input_files"] + basis["design_documents"]:
            path = root / entry["path"]
            if file_sha256(path) != entry["sha256"]:
                raise ValueError(f"Frozen input changed: {entry['path']}")
        return basis
    registry = json.loads((root / "data/manifests/design-documents.json").read_text(encoding="utf-8"))
    designs = []
    for d in registry["documents"]:
        path = Path(d["absolute_path"])
        if file_sha256(path) != d["sha256"]:
            raise ValueError("Design registry mismatch")
        designs.append({**d, "path": d["absolute_path"]})
    files = sorted((root / K3 / "prepared").glob("*.jsonl"))
    files += [root / FIRST / "prepared" / (n + ".jsonl") for n in
              ("chunks", "fact-candidates", "repair-overlays", "conflicts", "issues")]
    files += [root / FIRST / "metadata/selection.jsonl", root / "data/manifests/design-documents.json"]
    for overlay in rows(root / FIRST / "prepared/repair-overlays.jsonl"):
        files.append(root / overlay["path"])
    inputs = [{"path": p.relative_to(root).as_posix(), "sha256": file_sha256(p), "bytes": p.stat().st_size}
              for p in sorted(set(files))]
    basis = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "pipeline_version": VERSION,
             "stage": "K4 full existing corpus / M3-M4, offline P0/P1",
             "request": "现有全部资料一次统一处理，不再逐批选择；真实准确性缺口定点修复或明确阻断",
             "k3_batch_path": K3, "input_files": inputs, "design_documents": designs,
             "actually_read": {"architecture_v2_r1": ["1-4", "6.5-6.6", "14-16"],
                               "knowledge_v1_r3": ["5-7", "9-10"]},
             "execution_record": "docs/execution-records/20261026-knowledge-k4-full-corpus.md",
             "boundaries": ["no DB", "no embedding", "no network/API/OCR", "no approvals",
                            "raw/K3/previous K4 unchanged", "automatic checks are not manual semantic approval"]}
    target.parent.mkdir(parents=True, exist_ok=True)
    save(target, basis)
    return basis


def spool(root, batch):
    """Bound memory to one source's elements and one table rather than 1.4GB IR."""
    directory = batch / "working-inputs"
    if directory.exists():
        raise ValueError("Working spool already exists; use a fresh batch or replay output")
    directory.mkdir(parents=True)
    counts = Counter()
    for name in ("elements", "figures"):
        handles = OrderedDict()
        try:
            for record in rows(root / K3 / "prepared" / (name + ".jsonl")):
                key = (record["document_id"], name)
                if key not in handles:
                    if len(handles) >= 32:
                        handles.popitem(last=False)[1].close()
                    handles[key] = (directory / (key[0] + "." + name + ".jsonl")).open("a", encoding="utf-8", newline="\n")
                handles.move_to_end(key)
                handles[key].write(canonical_json(record) + "\n")
                counts[name] += 1
        finally:
            for handle in handles.values():
                handle.close()
    return directory, dict(counts)


def prepare(root, batch, output=None):
    from .k4_bulk_text import process_document
    from .k4_bulk_tables import process_table, repair_table_headers

    root, batch = Path(root).resolve(), Path(batch).resolve()
    start = time.perf_counter()
    basis = freeze(root, batch)
    output = Path(output).resolve() if output else batch / "prepared"
    if not output.is_relative_to(batch) or output.exists():
        raise ValueError("Output must be fresh and within batch")
    output.mkdir(parents=True)
    documents = {d["document_id"]: d for d in rows(root / K3 / "prepared/documents.jsonl")}
    applications = {a["document_id"]: a for a in rows(root / K3 / "prepared/applicability.jsonl")}
    capture_file = batch / "metadata/capture-observations.jsonl"
    captures = {c["document_id"]: c for c in rows(capture_file)} if capture_file.exists() else {}
    corrections_file = batch / "metadata/text-corrections.jsonl"
    corrections = {c["element_id"]: c for c in rows(corrections_file)} if corrections_file.exists() else {}
    controls = defaultdict(list)
    for c in rows(root / K3 / "prepared/source-content-controls.jsonl"):
        controls[c["source_sha256"]].append(c)
    context_controls = batch / "metadata/source-context-controls.jsonl"
    if context_controls.exists():
        for c in rows(context_controls):
            if c.get("review_status") != "root_visual_confirmed_scope_pending":
                raise ValueError("Unreviewed source context control")
            visual = c["visual_evidence"]
            if file_sha256(root / visual["path"]) != visual["sha256"]:
                raise ValueError("Source context visual evidence changed")
            controls[c["source_sha256"]].append(c)
    # Spooling is a reproducible local processing cache, never an alternate source.
    spool_root = output / "working-inputs"
    spool_root.mkdir()
    spool_started = time.perf_counter()
    spool_batch = output
    spool_root.rmdir()
    directory, input_counts = spool(root, spool_batch)
    stage_times = {"spool_seconds": time.perf_counter() - spool_started}
    overlays = {}
    for o in rows(root / FIRST / "prepared/repair-overlays.jsonl"):
        value = json.loads((root / o["path"]).read_text(encoding="utf-8"))
        table = value.get("table", value)
        overlays[o["source_table_id"]] = (table, o)
    counts = Counter()
    doc_counts = defaultdict(Counter)
    kind_counts = defaultdict(Counter)
    quality = {k: Counter() for k in ("chunk_types", "candidate_predicates", "candidate_topics", "document_statuses", "issues", "chunk_languages")}
    ids = defaultdict(set)
    with ExitStack() as stack:
        handles = {n: stack.enter_context((output / (n + ".jsonl")).open("w", encoding="utf-8", newline="\n")) for n in OUTPUTS}

        def emit(name, record):
            record = copy.deepcopy(record)
            if name in ("chunks", "fact-candidates"):
                for flag in ("facts_approved", "eligible_for_import", "eligible_for_online", "eligible_for_rule_use"):
                    if record.get(flag, False) is not False:
                        raise ValueError("Bulk worker attempted approval")
                    record[flag] = False
                expected_status = "draft" if name == "chunks" else "candidate"
                if record.get("review_status") != expected_status:
                    raise ValueError("Invalid offline status")
                key = "chunk_id" if name == "chunks" else "candidate_id"
                if record[key] in ids[name]:
                    raise ValueError(f"Duplicate {key}")
                ids[name].add(record[key])
                if name == "chunks" and record["content_sha256"] != text_sha256(record["content"]):
                    raise ValueError("Content hash mismatch")
                if name == "chunks":
                    record["chunk_index"] = doc_counts[record["document_id"]]["chunks"]
                    record["linkage_sha256"] = text_sha256(canonical_json(chunk_linkage(record)))
                    quality["chunk_types"][record["chunk_type"]] += 1
                    quality["chunk_languages"][record.get("language_tag", "und")] += 1
                    record["text_correction_refs"] = [corrections[key] for key in record.get("element_ids", []) if key in corrections]
                else:
                    quality["candidate_predicates"][record["predicate"]] += 1
                    quality["candidate_topics"].update(record.get("domains", [record.get("domain", "structured_table")]))
            if name == "dispositions":
                record.setdefault("input_kind", record.get("source_item_kind"))
                record.setdefault("input_id", record.get("source_item_id"))
                key = (record["input_kind"], str(record["input_id"]))
                if key in ids[name]:
                    raise ValueError("Duplicate input disposition")
                ids[name].add(key)
                kind_counts[record["input_kind"]][record.get("status", "unknown")] += 1
                quality["issues"].update(record.get("reason_codes", []))
            handles[name].write(canonical_json(record) + "\n")
            counts[name] += 1
            if record.get("document_id"):
                doc_counts[record["document_id"]][name] += 1

        def consume(result):
            for name, records in result.items():
                out_name = "fact-candidates" if name == "candidates" else name
                if out_name not in handles:
                    raise ValueError(f"Unknown worker output: {name}")
                for record in records:
                    emit(out_name, record)

        for document in documents.values():
            source = root / document["source_path"]
            if file_sha256(source) != document["source_sha256"]:
                raise ValueError("Original source changed")
        stage_times["source_hash_and_load_seconds"] = time.perf_counter() - start - stage_times["spool_seconds"]
        stage_start = time.perf_counter()
        for document_id, document in documents.items():
            def values(name):
                path = directory / (document_id + "." + name + ".jsonl")
                return list(rows(path)) if path.exists() else []
            elements = values("elements")
            for correction in apply_text_corrections(root, document, elements, corrections):
                emit("text-correction-overlays", correction)
            for overlay in annotate_content_roles(root, document, elements):
                emit("content-role-overlays", overlay)
            consume(process_document(document, elements, values("figures"),
                                     applications.get(document_id, {}), controls[document["source_sha256"]]))
        stage_times["text_and_figures_seconds"] = time.perf_counter() - stage_start
        stage_start = time.perf_counter()
        for table in rows(root / K3 / "prepared/tables.jsonl"):
            original_id = table["table_id"]
            original_rows = table.get("rows", [])
            overlay = original_id in overlays
            if original_id in overlays:
                replacement, evidence = overlays[original_id]
                table = {**table, **copy.deepcopy(replacement), "original_table_id": original_id,
                         "repair_evidence": evidence, "extraction_method": "prior_explicit_source_review_overlay"}
                emit("repair-overlays", evidence)
            else:
                repaired, repair = repair_table_headers(table)
                if repair:
                    repair_path = batch / "metadata/derived-header-overlays" / (original_id.split(":")[-1] + ".json")
                    content = canonical_json({"table": repaired, "repair_evidence": repair}) + "\n"
                    if repair_path.exists() and repair_path.read_text(encoding="utf-8") != content:
                        raise ValueError("Derived table repair changed without a new batch")
                    if not repair_path.exists():
                        repair_path.parent.mkdir(parents=True, exist_ok=True)
                        repair_path.write_text(content, encoding="utf-8", newline="\n")
                    evidence = {"path": repair_path.relative_to(root).as_posix(),
                                "sha256": file_sha256(repair_path), "source_table_id": original_id,
                                "repair_id": repair["repair_id"], "method": repair["method"]}
                    table, overlay = repaired, True
                    emit("repair-overlays", evidence)
            document = documents[table["document_id"]]
            result = process_table(table, document, applications.get(table["document_id"], {}), controls[document["source_sha256"]])
            if overlay:
                for disposition in result["dispositions"]:
                    if disposition["input_kind"] == "table_row":
                        disposition.update(input_kind="overlay_table_row", source_item_kind="overlay_table_row",
                                           input_id=table["table_id"] + ":" + str(disposition["row_index"]),
                                           source_item_id=table["table_id"] + ":" + str(disposition["row_index"]))
                for old_row in original_rows:
                    emit("dispositions", {"document_id": document["document_id"],
                        "document_version": document["document_version"], "source_sha256": document["source_sha256"],
                        "input_kind": "table_row", "input_id": original_id + ":" + str(old_row["row_index"]),
                        "table_id": original_id, "row_index": old_row["row_index"],
                        "status": "superseded_by_explicit_overlay", "reason_codes": ["prior_source_reviewed_table_repair"],
                        "repair_ref": evidence, "chunk_ids": [], "candidate_ids": []})
            consume(result)
            counts["input_tables"] += 1
            counts["input_table_rows"] += len(original_rows)
        stage_times["tables_seconds"] = time.perf_counter() - stage_start
        for document_id, document in documents.items():
            n = doc_counts[document_id]
            reasons = sorted(set(document.get("issues", [])))
            source_controls = controls[document["source_sha256"]]
            status = "drafts_prepared_pending_review" if n["chunks"] else "no_eligible_content_prepared"
            if any(c.get("decision") == "exclude_entire_source_from_K4_content" for c in source_controls):
                status = "excluded_by_source_control"
            record = {**document, "k4_status": status, "k4_counts": dict(n), "k4_reason_codes": reasons,
                      "document_key": "official-source:" + str(document.get("source_url") or "sha256:" + document["source_sha256"]),
                      "version": document["document_version"], "document_kind": "manufacturer_reference",
                      "published_at": None, "captured_at": captures.get(document_id, {}).get("captured_at"),
                      "source_capture_observations": captures.get(document_id, {}).get("observations", []),
                      "captured_at_status": "original_capture_metadata_projected" if captures.get(document_id, {}).get("captured_at") else "not_recorded_in_linked_original_metadata",
                      "source_controls": source_controls, "pipeline_version": VERSION,
                      "review_status": "draft", "facts_approved": False, "eligible_for_import": False,
                      "eligible_for_online": False, "eligible_for_rule_use": False,
                      "k4_scope": applications.get(document_id, {})}
            emit("documents", record)
            quality["document_statuses"][status] += 1
    summary = {"pipeline_version": VERSION, "source_count": len(documents), "counts": dict(counts),
               "input_counts": input_counts, "dispositions_by_kind_status": {k: dict(v) for k, v in kind_counts.items()},
               "processed_all_existing_sources": len(documents) == counts["documents"],
               "facts_approved": 0, "database_changes": 0, "embedding_calls": 0,
               "semantic_approval_complete": False,
               "prior_review_reference": FIRST, "basis_sha256": file_sha256(batch / "metadata/execution-basis.json")}
    summary["quality"] = {key: dict(value) for key, value in quality.items()}
    save(output / "summary.json", summary)
    save(output / "timing.json", {**stage_times, "total_seconds": time.perf_counter() - start,
                                  "manual_review_time": "not included", "cache": "fresh output"})
    return summary
