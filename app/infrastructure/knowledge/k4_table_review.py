"""Bounded source-observation review and targeted table repairs for K4 admission."""
import copy
import re
from urllib.parse import parse_qs, urlsplit

from .contracts import canonical_json, identity, text_sha256

VERSION = "oria.knowledge.k4.table-review:v1"


def normalized(value):
    return re.sub(r"[^a-z0-9\u3041-\u30fa\u3400-\u9fff]", "", str(value).casefold())


def table_role(table):
    headers = table.get("headers", [])
    keys = {normalized(value) for value in headers}
    text = " ".join(map(str, headers))
    if {"topic", "replies", "views", "activity"}.issubset(keys):
        return "navigation_topic_index"
    if {"lastcommitmessage", "lastcommitdate"}.issubset(keys):
        return "navigation_repository_index"
    qvl_model = bool(keys.intersection({"partno", "partnumber", "modulepn", "model"}) or "モジュール" in text)
    qvl_config = bool(re.search(r"(?i)(?:DIMM|DDR|SPD|RAMSpeed|RunSpeed|Memory.socket|メモリ|速度)", text))
    if qvl_model and qvl_config:
        return "memory_qvl_source_observation"
    if keys.intersection({"downloadversion", "version", "biosversion"}) and keys.intersection({"downloaddescription", "description", "releasedate", "downloadrelease"}):
        return "bios_release_source_observation"
    if keys.intersection({"cpuno", "cpumodel", "processor", "cpuname", "cpufamily"}) and keys.intersection({"result", "corename", "stepping", "validatedsincebios", "sincebios", "cpuspeed"}):
        return "cpu_support_source_observation"
    if table.get("source_record_array_pointer") == "/contents":
        return "unlabelled_flat_source_array"
    values = [str(value) for row in table.get("rows", []) for value in row.get("values", [])]
    if not any(value.strip() for value in values):
        return "empty_grid"
    if table.get("column_count") == 1:
        return "single_column_layout_or_list"
    if any("..." in str(value) or "…" in str(value) for value in table.get("rows", [{}])[0].get("values", [])):
        return "truncated_header_grid"
    if any(str(header).strip() for header in headers):
        return "labelled_source_table"
    property_label = re.compile(r"(?i)^(?:cpu|processor|socket|chipset|memory(?: slots| support)?|maximum memory|storage|expansion slots|usb|audio|lan|wireless|graphics|display|bios|form factor|dimensions|weight|voltage|power|capacity|interface|fan headers|cpu support|处理器|內存|内存|插槽|芯片组|尺寸|接口|电压|功率|容量)\s*[:：]?$")
    rows = table.get("rows", [])
    if table.get("column_count") == 2 and len(rows) >= 2:
        labels = [str(row.get("values", [""])[0]).strip() for row in rows]
        if all(property_label.fullmatch(label) for label in labels) and len(set(labels)) >= 2:
            return "literal_property_value_pairs"
    return "unresolved_semantic_grid"


def source_scope_review(document, raw):
    """Review known official response/capture contracts, preserving authority limits."""
    url = document.get("source_url") or ""
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    evidence = []
    result = {"source_sha256": document["source_sha256"], "source_url": url,
              "source_scope_reviewed": False, "source_model": None, "board_revision": None,
              "cpu_test_scope": None, "known_source_role": None,
              "scope_authority": "unreviewed", "scope_review_evidence": evidence,
              "exact_product_identity_approved": False, "eligible_for_rule_use": False,
              "review_method": VERSION}
    if not isinstance(raw, dict):
        return result

    def scalar(pointer, value):
        evidence.append({"kind": "source_json_pointer", "json_pointer": pointer,
                         "quoted_original": value, "source_sha256": document["source_sha256"]})

    if parsed.hostname in {"www.msi.cn", "www.msi.com"} and parsed.path == "/api/v1/product/support/panel":
        body, status = raw.get("result", {}), raw.get("status", {})
        if isinstance(body, dict) and status.get("code") == 200 and body.get("category") == "mb" and isinstance(body.get("title"), str) and body["title"].strip():
            for pointer, value in [("/status/code", status["code"]), ("/result/category", body["category"]), ("/result/title", body["title"])]:
                scalar(pointer, value)
            role = query.get("type", [None])[0]
            result.update(source_scope_reviewed=True, source_model=body["title"],
                          known_source_role={"bios": "bios_release", "cpu": "cpu_support", "memory": "memory_qvl"}.get(role, role),
                          scope_authority="source_response_printed_model")
    elif parsed.hostname == "www.asus.com" and "/support/" in parsed.path:
        model = query.get("model", [None])[0]
        endpoint = parsed.path.rsplit("/", 1)[-1]
        if (endpoint in {"GetPDQVLMemory", "GetPDQVLCPU", "GetPDCPUList", "GetPDBIOS"}
                and raw.get("Status") == "SUCCESS" and model and isinstance(raw.get("Result"), (dict, list))):
            scalar("/Status", raw["Status"])
            evidence.append({"kind": "source_url_query", "source_url": url, "parameter": "model", "quoted_original": model})
            result.update(source_scope_reviewed=True, source_model=model,
                          scope_authority="official_endpoint_request_model_scope")
            result["known_source_role"] = "memory_qvl" if endpoint == "GetPDQVLMemory" else "cpu_support" if endpoint in {"GetPDQVLCPU", "GetPDCPUList"} else "bios_release" if endpoint == "GetPDBIOS" else None
            if isinstance(raw["Result"], dict) and raw["Result"].get("Model"):
                scalar("/Result/Model", raw["Result"]["Model"])
                result.update(source_model=raw["Result"]["Model"], scope_authority="source_response_printed_model")
            if query.get("CPUSeries"):
                result["cpu_test_scope"] = query["CPUSeries"][0]
                evidence.append({"kind": "source_url_query", "source_url": url, "parameter": "CPUSeries", "quoted_original": result["cpu_test_scope"]})
    elif parsed.hostname and (parsed.hostname == "gigabyte.com" or parsed.hostname.endswith(".gigabyte.com")) and document.get("format") == "rendered_dom_json":
        from lxml import html
        title = raw.get("board_title")
        fragment = raw.get("rendered_html")
        if isinstance(title, str) and title.strip() and isinstance(fragment, str) and "<table" in fragment:
            scalar("/board_title", title)
            result.update(source_scope_reviewed=True, source_model=title,
                          known_source_role=raw.get("content_role") or raw.get("document_kind"),
                          scope_authority="archived_official_DOM_capture_scope")
            tree = html.fromstring(fragment).getroottree()
            selectors = tree.xpath('//input[contains(concat(" ",normalize-space(@class)," ")," module-select-now-item ")][@placeholder]')
            for selector in selectors:
                if "CPU" in " ".join(selector.getparent().getparent().itertext()):
                    result["cpu_test_scope"] = selector.get("placeholder")
                    evidence.append({"kind": "source_embedded_html_attribute", "json_pointer": "/rendered_html",
                                     "xpath": tree.getpath(selector), "attribute": "placeholder", "quoted_original": selector.get("placeholder")})
                    break
            revision = re.search(r"\(Rev\.\s*([^)]*)\)", title)
            if revision:
                result["board_revision"] = revision.group(1)
    elif parsed.hostname in {"www.asrockchina.com", "www.asrock.com"} and parsed.path.endswith("/productGet.asp"):
        if raw.get("status") == "ok" and raw.get("model"):
            scalar("/status", raw["status"]); scalar("/model", raw["model"])
            result.update(source_scope_reviewed=True, source_model=raw["model"],
                          known_source_role="unlabelled_flat_cpu_array", scope_authority="source_response_printed_model")
            if raw.get("remark"):
                scalar("/remark", raw["remark"])
    return result


def binding_errors(table):
    cells = {cell.get("cell_id"): cell for cell in table.get("cells", [])}
    errors = []
    for row in table.get("rows", []):
        if len(row.get("values", [])) != table.get("column_count") or len(row.get("cell_ids", [])) != len(row.get("values", [])):
            errors.append({"row_index": row.get("row_index"), "reason": "row_width_mismatch"})
            continue
        for column, (value, cell_id) in enumerate(zip(row["values"], row["cell_ids"])):
            cell = cells.get(cell_id)
            reason = None
            if cell is None:
                reason = "source_cell_missing"
            elif str(value).split() != str(cell.get("text", "")).split():
                reason = "source_cell_value_mismatch"
            elif not cell.get("source_regions"):
                reason = "source_cell_region_missing"
            elif any(region.get("source_sha256") != table.get("source_sha256") for region in cell["source_regions"]):
                reason = "source_cell_identity_mismatch"
            elif not cell.get("column_index", -1) <= column < cell.get("column_index", -1) + cell.get("colspan", 1):
                reason = "source_cell_column_mismatch"
            if reason:
                errors.append({"row_index": row["row_index"], "column_index": column, "cell_id": cell_id, "reason": reason})
    return errors


def review_table(table, document, scope=None, controls=()):
    """One disposition per original table; never grants hardware-rule approval."""
    scope = scope or source_scope_review(document, None)
    source_id = table.get("original_table_id", table["table_id"])
    role = table_role(table)
    errors = binding_errors(table)
    reasons = []
    decisions = {control.get("decision") for control in controls if control.get("source_sha256", document["source_sha256"]) == document["source_sha256"]}
    identity_mismatch = any(table.get(key) != document[key] for key in ("document_id", "document_version", "source_sha256"))
    if identity_mismatch or scope.get("source_sha256", document["source_sha256"]) != document["source_sha256"]:
        decision = "quarantined"; reasons.append("source_document_or_scope_identity_mismatch")
    elif "exclude_entire_source_from_K4_content" in decisions:
        decision = "excluded_source_control"; reasons.append("source_relevance_explicitly_rejected")
    elif "page_scope_review_required" in decisions:
        decision = "quarantined"; reasons.append("mixed_catalogue_page_scope_unconfirmed")
    elif role == "empty_grid":
        decision = "non_content"; reasons.append("all_original_cells_empty")
    elif role.startswith("navigation_"):
        decision = "non_knowledge_index"; reasons.append("explicit_forum_or_repository_directory_columns")
    elif role == "single_column_layout_or_list":
        decision = "route_to_narrative_review"; reasons.append("no_column_relation_claimed_keep_original_text")
    elif role == "unlabelled_flat_source_array":
        decision = "quarantined"; reasons.append("flat_values_lack_source_column_schema")
    elif role in {"unresolved_semantic_grid", "truncated_header_grid"}:
        decision = "quarantined"; reasons.append("header_or_semantic_relation_unconfirmed")
    elif errors:
        decision = "partial_source_observation"; reasons.append("some_rows_have_unresolved_cell_bindings")
    elif scope.get("source_scope_reviewed") and role in {"memory_qvl_source_observation", "cpu_support_source_observation", "bios_release_source_observation"}:
        decision = "reviewed_source_observation_only"; reasons.append("official_field_template_and_source_scope_checked")
    else:
        decision = "source_bound_review_pending"; reasons.append("source_scope_or_field_semantics_need_review")
    restrictions = ["not_a_complete_compatibility_fact", "source_only_not_internally_approved_product_identity", "no_implicit_pcb_or_minimum_bios", "no_online_or_database_activation"]
    if role == "memory_qvl_source_observation":
        restrictions += ["not_listed_is_not_unsupported", "retain_cpu_test_scope_and_population_conditions", "do_not_infer_missing_speed_or_voltage_units"]
    if role == "cpu_support_source_observation":
        restrictions += ["download_artifact_is_not_minimum_bios", "exact_cpu_and_current_bios_not_inferred"]
    return {"review_id": identity("k4-table-review", VERSION, source_id, table["table_id"], role, scope, errors, decision),
            "table_id": source_id, "effective_table_id": table["table_id"],
            **{key: document[key] for key in ("document_id", "document_version", "source_sha256")},
            "table_role": role, "decision": decision, "reason_codes": reasons,
            "source_table_record_sha256": text_sha256(canonical_json(table)),
            "row_count": len(table.get("rows", [])), "binding_error_count": len(errors), "binding_errors": errors,
            "source_regions": table.get("source_regions", []), "scope_review": scope,
            "scope_review_evidence": scope.get("scope_review_evidence", []), "restrictions": restrictions,
            "source_observation_reviewed": decision == "reviewed_source_observation_only",
            "eligible_for_rule_use": False, "eligible_for_online": False, "eligible_for_import": False,
            "facts_approved": False, "reviewer_method": VERSION}


def repair_explicit_blank_cell(table, document, evidence):
    """A reviewed source blank becomes a located empty cell, never False/zero."""
    if evidence.get("review_status") != "agent_visual_confirmed_pending_root_review":
        raise ValueError("Exact original-page blank review required")
    if evidence.get("source_sha256") != document["source_sha256"] or table.get("source_sha256") != document["source_sha256"]:
        raise ValueError("Blank repair source mismatch")
    if table.get("original_table_id", table["table_id"]) != evidence["table_id"]:
        raise ValueError("Blank repair table mismatch")
    result = copy.deepcopy(table)
    row = next(row for row in result["rows"] if row["row_index"] == evidence["row_index"])
    column = evidence["column_index"]
    if row["values"] != evidence["row_values"] or row["values"][column] != "" or row["cell_ids"][column] is not None:
        raise ValueError("Blank repair original row changed")
    if not evidence.get("native_region_text_empty") or not evidence.get("visual_evidence"):
        raise ValueError("Blank repair lacks source blank evidence")
    region = copy.deepcopy(evidence["source_region"])
    if region["source_sha256"] != document["source_sha256"] or region["page_number"] != evidence["physical_page"]:
        raise ValueError("Blank repair source region mismatch")
    cell_id = identity("k4-reviewed-source-blank-cell", document["source_sha256"], table["table_id"], row["row_index"], column, region)
    row["cell_ids"][column] = cell_id
    result["cells"].append({"cell_id": cell_id, "row_index": row["row_index"], "column_index": column,
                            "rowspan": 1, "colspan": 1, "text": "", "is_header": False,
                            "source_regions": [region], "blank_semantics": "source_empty_not_false_not_unsupported",
                            "extraction_method": "reviewed_native_blank_geometry"})
    result["original_table_id"] = table.get("original_table_id", table["table_id"])
    result["table_id"] = identity("k4-reviewed-blank-overlay", table["table_id"], cell_id)
    repair = {"repair_id": identity("k4-reviewed-blank-repair", table["table_id"], cell_id),
              "source_table_id": result["original_table_id"], "parent_table_id": table["table_id"],
              "source_table_record_sha256": text_sha256(canonical_json(table)), "new_cell_id": cell_id,
              "method": "exact_visual_and_native_empty_cell_geometry", "evidence": evidence,
              "original_values_modified": False, "facts_approved": False}
    return result, repair
