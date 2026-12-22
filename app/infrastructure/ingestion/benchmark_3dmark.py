"""Offline import of the frozen local-model 3DMark collection and continuation.

No collector is imported: some old collector state constructors append files.
Unconfirmed identities and explicit configuration conflicts never gain a match
merely because another query returned the same result ID.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PROVIDER = "3dmark"
CPU_METRICS = {
    "physicsScore", "allCoresScore", "singleCoreScore", "twoCoresScore",
    "fourCoresScore", "eightCoresScore", "sixteenCoresScore", "cpu_test_fps",
}
CPU_SCOPES = {
    "model", "normalized_full_model", "explicit_revision",
    "confirmed_model_alias_exact_MPN", "confirmed_model_alias_exact_local_MPN",
    "exact_normalized_CPU_model_label_configuration_unverified",
}
API_UNITS = {"bandwidth": "MB/s", "accessTime": "microseconds"}


def read_rows(path: Path):
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                if line.strip():
                    yield number, json.loads(line)


def result_key(suite: str, result_id, url: str) -> str:
    parsed = urlsplit(url)
    parts = parsed.path.strip("/").split("/")
    if (parsed.hostname != "www.3dmark.com" or len(parts) != 2
            or parts[1] != str(result_id) or not parts[1].isdigit()):
        raise ValueError(f"3DMark result identity mismatch: {url!r}, {result_id!r}")
    return f"{suite}:{parts[0]}:{result_id}"


def metric_category(suite: str, metric: str) -> str:
    if suite == "windows-strg":
        return "Storage"
    if metric in CPU_METRICS:
        return "CPU"
    if metric == "graphicsScore" or metric.startswith("graphics_test"):
        return "GPU"
    return "System"


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def model_key(value):
    return re.sub(r"[^A-Z0-9]", "", str(value).upper())


def detail_configuration(row: dict) -> dict:
    result = {"tested_drive_fields": row.get("tested_drive_fields", [])}
    gpu_section = False
    for field in row.get("fields", []):
        label, value = field["label"], field["value_text"]
        if label == "Graphics Card":
            result["detail_gpu"] = value
            gpu_section = True
        elif label == "Processor":
            result["detail_cpu"] = value
            gpu_section = False
        elif label == "# of cards":
            match = re.search(r"\d+", value)
            if match:
                result["detail_gpu_count"] = int(match.group())
        elif gpu_section and label == "Memory":
            match = re.fullmatch(r"([\d,. ]+)\s*(MB|GB)", value, flags=re.I)
            if match:
                amount = float(match[1].replace(",", "").replace(" ", ""))
                result["detail_gpu_memory_gb"] = amount / 1024 if match[2].upper() == "MB" else amount
        elif label == "Physical / logical processors":
            result["cpu_physical_logical_text"] = value
    return result


def match_decision(target: dict, identity: dict, raw: dict, details: list[dict], task_id: str):
    """Return a qualification without relaxing explicit prior rejections."""
    category = target["category"]
    scope = identity.get("identity_scope", "unmatched")
    reason = None
    if identity.get("warning") or identity.get("raw_identity_ambiguous"):
        reason = "source_identity_warning"
    elif category == "CPU" and scope not in CPU_SCOPES:
        reason = "CPU_model_or_revision_not_confirmed"
    elif category == "GPU" and not (scope in {"chip_only", "explicit_vram_capacity"}
            or scope.startswith("chip_only_") or scope.startswith("chip_and_explicit_")
            or scope.startswith("confirmed_exact_")):
        reason = "GPU_identity_not_confirmed"
    elif category == "Storage" and scope != "model_and_capacity_reference":
        reason = "tested_drive_model_and_capacity_not_confirmed"
    rejected = [binding for detail in details for binding in detail.get("rejected_bindings", [])
                if binding.get("task_id") == task_id]
    if rejected:
        return "rejected", rejected[0].get("reason", "prior_explicit_binding_rejection"), scope
    spec = target.get("spec", {})
    configs = [detail_configuration(detail) for detail in details]
    if category == "GPU":
        counts = [raw.get("gpuCount")] + [c.get("detail_gpu_count") for c in configs]
        if any(c is not None and c != 1 for c in counts):
            return "rejected", "not_single_GPU_configuration", scope
        if not any(c == 1 for c in counts):
            reason = reason or "single_GPU_configuration_not_confirmed"
        labels = [raw.get("gpu", "")] + [c.get("detail_gpu", "") for c in configs]
        capacities = [float(m) for label in labels for m in re.findall(r"\b(\d+(?:\.\d+)?)\s*GB\b", label, flags=re.I)]
        capacities += [c["detail_gpu_memory_gb"] for c in configs if "detail_gpu_memory_gb" in c]
        expected = spec.get("memory_gb")
        if expected and any(not math.isclose(capacity, expected, rel_tol=.01) for capacity in capacities):
            return "rejected", "explicit_GPU_memory_capacity_conflict", scope
        memory_types = {m.upper() for label in labels for m in re.findall(r"\b(?:GDDR\dX?|HBM\dE?)\b", label, flags=re.I)}
        expected_type = spec.get("memory_type")
        if expected_type and any(memory != expected_type.upper() for memory in memory_types):
            return "rejected", "explicit_GPU_memory_type_conflict", scope
    if category == "Storage":
        if raw.get("test") != "DM_STORAGE_TEST" or not raw.get("storageModel"):
            reason = reason or "not_an_actual_tested_drive_record"
        tested = {model_key(f["value_text"]) for detail in details
                  for f in detail.get("tested_drive_fields", []) if f.get("label") == "Drive model"}
        if tested and model_key(raw.get("storageModel", "")) not in tested:
            return "rejected", "tested_drive_detail_conflicts_with_API_drive", scope
    return ("unverified", reason, scope) if reason else ("confirmed", None, scope)


def merged_metric(api: dict | None, detail: dict) -> dict:
    """Details enrich API metrics; genuine conflicts remain quarantined."""
    result = {**detail}
    if detail.get("source_value_conflict"):
        result.update(value=None, value_status="conflict")
    elif api:
        old, new = api.get("value"), detail.get("value")
        equal = old == new
        if number(old) and number(new):
            tolerance = .5 if detail.get("unit") == "points" else 1e-6
            equal = math.isclose(old, new, rel_tol=1e-7, abs_tol=tolerance)
        if not equal:
            result.update(value=None, value_status="conflict")
            result["conflicting_observations"] = [api, detail]
    return result


def _date(text):
    if not text:
        return None
    try:
        return datetime.strptime(text, "%B %d %Y").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


def explicit_result_validity(document: str) -> str:
    """Read UL's actual result-status heading, not arbitrary template text."""
    headings = {html.unescape(re.sub(r"<[^>]+>", "", text)).strip().casefold()
                for text in re.findall(r"<h3\b[^>]*>(.*?)</h3\s*>", document, flags=re.I | re.S)}
    if "invalid result" in headings:
        return "invalid"
    if "valid result" in headings:
        return "valid"
    return "unverified"


def source_validity_metadata(evidence: list[dict]) -> dict:
    """A valid-only query filter is not an exposed per-result UL status."""
    observed = set()
    for item in evidence:
        url = item.get("url") or item.get("source_url")
        if not url:
            continue
        query = parse_qs(urlsplit(url).query)
        if "showInvalidResults" in query:
            observed.update(value.lower() for value in query["showInvalidResults"])
    return {"observed_query_showInvalidResults": sorted(observed),
            "query_excludes_invalid_results": observed == {"false"},
            "query_filter_is_not_individual_validation_status": True}


def _local_validity_index(root: Path):
    frozen = root / "data/benchmarks/3dmark/20261021"
    paths = [frozen / "records" / f"{name}.jsonl" for name in
             ("http-detail-fields", "browser-detail-fields", "browser-fragment-detail-fields")]
    paths.append(frozen.parent / "20261021-continuation-01/records/detail-fields.jsonl")
    result, documents = {}, {}
    for path in paths:
        for _, detail in read_rows(path):
            if detail.get("capture_usable_as_benchmark") is False:
                continue
            rid = detail.get("result_id") or detail["source_url"].rstrip("/").split("/")[-1]
            key = result_key(detail["suite_slug"], rid, detail["source_url"])
            sources = detail.get("response_evidence", []) + ([detail] if detail.get("file") else [])
            for source in sources:
                file = source.get("response_file") or source.get("file")
                digest = source.get("sha256")
                if not file or not digest:
                    continue
                if file not in documents:
                    body = Path(file).read_bytes()
                    if hashlib.sha256(body).hexdigest() != digest:
                        raise ValueError(f"3DMark validity source SHA mismatch: {file}")
                    documents[file] = explicit_result_validity(body.decode("utf-8", errors="replace"))
                status = documents[file]
                if status == "unverified":
                    continue
                current = result.setdefault(key, {"status": status, "evidence": []})
                if status == "invalid":
                    current["status"] = "invalid"
                item = {"file": file, "sha256": digest, "status_heading": status,
                        "extraction": "exact_result_status_h3_heading_in_saved_source"}
                if item not in current["evidence"]:
                    current["evidence"].append(item)
    return result


def refresh_3dmark_validity(root: Path, stage) -> dict:
    """Enrich an already prepared stage without rerunning normalization.

    Unknown UL status remains unknown. Display coverage must separately use a
    confirmed local match, a passed positive value, and no explicit invalid run.
    """
    details = _local_validity_index(root)
    counts = Counter()
    for row in stage.iter_rows("benchmark_runs"):
        if row["import_id"] != stage.batch_ids[PROVIDER]:
            continue
        key = row["ingest_key"].removeprefix(f"{PROVIDER}:")
        state = details.get(key, {"status": "unverified", "evidence": []})
        refs = row.get("evidence_refs", {})
        evidence = refs.get("observations", refs.get("records", [])) if isinstance(refs, dict) else refs
        metadata = {**row.get("source_metadata", {}),
                    "source_query_validity": source_validity_metadata(evidence),
                    "UL_result_validity": {"status": state["status"], "evidence": state["evidence"],
                        "unknown_is_not_invalid_or_a_failed_local_model_match": True}}
        stage.put("benchmark_runs", {**row, "validity_status": state["status"], "source_metadata": metadata}, merge=True)
        counts[state["status"]] += 1
    stage.commit()
    return {"run_UL_validity_status_counts": dict(counts),
            "display_eligibility": "confirmed_local_match_and_passed_positive_value_and_run_not_explicitly_invalid",
            "no_unverified_status_promoted_from_query_filter": True}


def prepare_3dmark(root: Path, stage) -> dict:
    """Read existing files only and populate the common persistent stage."""
    frozen = root / "data/benchmarks/3dmark/20261021"
    continuation = frozen.parent / "20261021-continuation-01"
    def source_rows(path):
        if path.exists():
            stage.register_input(path)
        return read_rows(path)

    target_path = frozen / "metadata/local-targets.jsonl"
    targets = {r["target_id"]: r for _, r in source_rows(target_path)}
    product_targets = {product: key for key, row in stage.targets_by_key.items()
                       for product in row.get("product_ids", [])}
    target_bridge = {}
    for key, row in targets.items():
        if key in stage.targets_by_key:
            target_bridge[key] = [key]
        elif row["category"] == "Storage":
            # The storage collector groups duplicate local products, whereas
            # the canonical PassMark input keeps one target per product.
            target_bridge[key] = sorted({product_targets[p] for p in row["product_ids"]})
        else:
            raise ValueError(f"Unmapped 3DMark target: {key}")
    stage.register_input(frozen / "metadata/suite-manifest.json")
    manifest = json.loads((frozen / "metadata/suite-manifest.json").read_text(encoding="utf-8"))
    suites = {s["slug"]: s for s in manifest["suites"]}
    suite_ids = {}
    for schema in suites.values():
        if schema.get("platform") != "Windows":
            continue
        code = schema["code"]
        suite_ids[schema["slug"]] = stage.suite(PROVIDER, code, schema["slug"], schema["name"],
            "Storage" if code == "strg" else "CPU" if code == "crc P" else "System",
            "Individual public results; score-descending query sampling is not a representative default.")
    metrics = {}
    detail_index = {}
    detail_files = [frozen / "records" / f"{name}.jsonl" for name in
                    ("http-detail-fields", "browser-detail-fields", "browser-fragment-detail-fields")]
    detail_files += [continuation / "records/detail-fields.jsonl"]
    for path in detail_files:
        for line, row in source_rows(path):
            if not row.get("canonical_metrics") or row.get("capture_usable_as_benchmark") is False:
                continue
            rid = str(row.get("result_id") or row["source_url"].rstrip("/").split("/")[-1])
            key = result_key(row["suite_slug"], rid, row["source_url"])
            detail_index.setdefault(key, []).append((path, line, row))
    counts = Counter()
    seen = set()
    digest_cache = {}
    single_path = continuation / "records/confirmed-single-public-result-exceptions.jsonl"
    single_exceptions = {r["task_id"]: r for _, r in source_rows(single_path)}

    def evidence(source: dict):
        file = source.get("response_file") or source.get("file")
        digest = source.get("sha256")
        if file and digest:
            path = Path(file)
            if file not in digest_cache:
                digest_cache[file] = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest_cache[file] != digest:
                raise ValueError(f"3DMark source SHA mismatch: {file}")
            stage.register_input(path)
        return {key: source[key] for key in ("url", "source_url", "retrieved_at", "response_file", "file", "sha256", "status") if key in source}

    def metric_id(suite, code, unit):
        key = (suite, code)
        if key not in metrics:
            direction = "lower_better" if "access_time" in code or code == "accessTime" else "higher_better"
            metrics[key] = stage.metric(suite_ids[suite], code, code, unit, direction,
                metric_category(suite, code), "latency" if direction == "lower_better" else "subscore")
        return metrics[key]

    def ingest(suite, raw, sources, file, line=None):
        if suite not in suite_ids or not raw.get("url"):
            return
        rid = str(raw["resultId"])
        key = result_key(suite, rid, raw["url"])
        details = detail_index.get(key, [])
        canonical = {code: {"value": value, "unit": API_UNITS.get(code, "points"), "value_status": "source_numeric_value"}
                     for code, value in raw.items() if code in suites[suite].get("score_types", {}) or suite == "windows-strg" and code == "accessTime"}
        config = {"cpu": raw.get("cpu"), "gpu": raw.get("gpu"), "gpu_count": raw.get("gpuCount"),
                  "tested_storage_model": raw.get("storageModel"), "source_test": raw.get("test"),
                  "maxClock": raw.get("maxClock"), "coreClock": raw.get("coreClock"), "memClock": raw.get("memClock")}
        ev = [evidence(source) for source in sources]
        ev.append({"file": str(file.relative_to(root)), "line": line})
        versions = {detail.get("source_test_version") for _, _, detail in details if detail.get("source_test_version")}
        version = next(iter(versions)) if len(versions) == 1 else None
        for detail_file, detail_line, detail in details:
            config.update(detail_configuration(detail))
            for code, value in detail["canonical_metrics"].items():
                canonical[code] = merged_metric(canonical.get(code), value)
            ev.extend(evidence(source) for source in detail.get("response_evidence", []))
            if detail.get("file"):
                ev.append(evidence(detail))
            ev.append({"file": str(detail_file.relative_to(root)), "line": detail_line})
        run_id = stage.run(PROVIDER, key, suite_id=suite_ids[suite], record_kind="user_run",
            external_result_id=rid, result_namespace=urlsplit(raw["url"]).path.split("/")[1],
            benchmark_version=version, comparison_group=f"3dmark:{suite}:{version or 'version-unobserved'}",
            source_url=raw["url"], measured_at=_date(raw.get("date")),
            retrieved_at=next((s.get("retrieved_at") for s in sources if s.get("retrieved_at")), None),
            configuration=config, validity_status="unverified", detail_state="partial" if details else "not_fetched",
            evidence_refs={"observations": ev}, source_metadata={"source_date_text": raw.get("date"),
                "sampling_bias": "descending_score_queries_not_representative_population",
                "source_test_versions": sorted(versions), "version_conflict": len(versions) > 1,
                "not_recommendation_primary": True})
        for code, value in canonical.items():
            unit = value.get("unit")
            mid = metric_id(suite, code, unit)
            val = value.get("value")
            status = "na" if value.get("value_status") == "source_explicit_NA" else "conflict" if value.get("value_status") == "conflict" else "invalid" if number(val) and val < 0 else "valid" if number(val) else "missing"
            existing = stage.get("benchmark_values", stage.value_id(run_id, mid, metric_category(suite, code)))
            if existing:
                if existing.get("value_status") == "conflict":
                    continue
                if existing.get("value") is not None and status == "valid" and not math.isclose(float(existing["value"]), val, rel_tol=1e-7, abs_tol=.5 if unit == "points" else 1e-6):
                    status = "conflict"
                    value["previous_API_observation"] = existing.get("value")
            stage.value(run_id, mid, metric_category(suite, code), value=val if status in {"valid", "invalid"} else None,
                source_model_name=raw.get("cpu") if metric_category(suite, code) == "CPU" else raw.get("gpu") if metric_category(suite, code) == "GPU" else raw.get("storageModel") if metric_category(suite, code) == "Storage" else None,
                original_unit=unit, raw_value_text=str(val) if val is not None else value.get("value_status"),
                value_status=status, value_kind="user_measured", validation_status="quarantined" if status in {"conflict", "invalid"} else "passed" if status == "valid" else "pending",
                calculation_metadata={"source_metric": value, "zero_preserved_not_positive_coverage": val == 0})
        if key not in seen:
            counts["runs"] += 1
            seen.add(key)

    def bind(ref, raw, file, line=None):
        target_key = ref["target_id"]
        if target_key not in targets or target_key not in target_bridge:
            raise ValueError(f"Unknown 3DMark target: {target_key}")
        target = targets[target_key]
        suite = ref["suite_slug"]
        key = result_key(suite, ref["result_id"], ref["url"])
        run_id = stage.run_id(PROVIDER, key)
        run = stage.get("benchmark_runs", run_id)
        if not run:
            raise ValueError(f"3DMark binding without source result: {key}")
        identity = ref.get("identity") or {"identity_scope": ref.get("identity_scope", "unmatched")}
        status, reason, scope = match_decision(target, identity, raw,
            [r for _, _, r in detail_index.get(key, [])], ref["task_id"])
        if ref.get("identity_qualified_reference") is False and status == "confirmed":
            status, reason = "unverified", "frozen_reference_identity_not_qualified"
        for (metric_suite, code), mid in metrics.items():
            if metric_suite != suite or metric_category(suite, code) != target["category"]:
                continue
            vid = stage.value_id(run_id, mid, target["category"])
            value = stage.get("benchmark_values", vid)
            if not value:
                continue
            match_status, rejection = status, reason
            if value["value_status"] != "valid" or not number(value.get("value")) or value["value"] <= 0:
                match_status, rejection = "rejected", "metric_not_positive_valid_numeric_value"
            for canonical_target in target_bridge[target_key]:
                stage.match(PROVIDER, canonical_target, vid, mid, scope,
                    match_status=match_status, match_method="reviewed_source_binding_with_explicit_configuration_veto",
                    match_evidence={"source_record_file": str(file.relative_to(root)), "source_line": line,
                        "original_identity": identity, "task_id": ref["task_id"],
                        "original_source_target_key": target_key,
                        "canonical_bridge_basis": "local_product_ids_no_name_rematching",
                        "confirmed_single_public_result_exception": single_exceptions.get(ref["task_id"]),
                        "single_card_is_not_retail_board_or_VRAM_proof": target["category"] == "GPU",
                        "not_representative_default": True}, rejection_reason=rejection,
                    prepared_record_key=f"{ref['task_id']}:{key}:{code}")
                counts[f"match_attempts_{match_status}"] += 1

    for path in sorted((frozen / "checkpoints/local-baselines").glob("*.json")):
        stage.register_input(path)
        cp = json.loads(path.read_text(encoding="utf-8"))
        for raw in cp.get("observations", []):
            ingest(cp["suite_slug"], raw, cp.get("http", []), path)
    for path in sorted((frozen / "records/local-samples").glob("*/selected-results.jsonl")):
        for line, row in source_rows(path):
            sources = [r["evidence"] for r in row.get("local_references", [])]
            ingest(row["suite_slug"], row["raw_result"], sources, path, line)
            for ref in row.get("local_references", []):
                bind({**ref, "suite_slug": row["suite_slug"], "result_id": row["result_id"], "url": row["raw_result"]["url"]}, row["raw_result"], path, line)
    # Frozen references include independently checked cross-component identities.
    path = frozen / "records/model-suite-result-references.jsonl"
    for line, ref in source_rows(path):
        run = stage.get("benchmark_runs", stage.run_id(PROVIDER, result_key(ref["suite_slug"], ref["result_id"], ref["url"])))
        config = run["configuration"]
        raw = {"gpuCount": config.get("gpu_count"), "gpu": config.get("gpu"), "test": config.get("source_test"), "storageModel": config.get("tested_storage_model")}
        bind(ref, raw, path, line)
    path = continuation / "records/primary-query-responses.jsonl"
    for line, row in source_rows(path):
        job = row["job"]
        for raw in row["response"].get("results", []):
            ingest(job["suite_slug"], raw, [row["http"]], path, line)
            for ref in job["local_tasks"]:
                bind({**ref, "suite_slug": job["suite_slug"], "result_id": raw["resultId"], "url": raw["url"]}, raw, path, line)
    path = continuation / "records/adopted-cross-references.jsonl"
    for line, ref in source_rows(path):
        run = stage.get("benchmark_runs", stage.run_id(PROVIDER, result_key(ref["suite_slug"], ref["result_id"], ref["url"])))
        config = run["configuration"]
        raw = {"gpuCount": config.get("gpu_count"), "gpu": config.get("gpu"), "test": config.get("source_test"), "storageModel": config.get("tested_storage_model")}
        bind(ref, raw, path, line)
    # Details from global probes are kept as source files but only attached to
    # collected local-task results; they do not silently widen the import scope.
    counts["independent_raw_files_SHA_verified"] = len(digest_cache)
    counts["details_without_local_result_not_imported"] = sum(key not in seen for key in detail_index)
    counts["confirmed_single_public_result_exceptions_retained"] = len(single_exceptions)
    validity_summary = refresh_3dmark_validity(root, stage)
    return {"provider": PROVIDER, "counts": dict(counts), "network_requests": 0,
        "scope": "frozen_and_continuation_local_task_results_only", "recommendation_enabled": False,
        "representative_display_defaults_selected": False, **validity_summary}
