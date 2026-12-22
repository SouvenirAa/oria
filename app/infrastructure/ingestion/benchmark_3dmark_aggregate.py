"""Compact, display-only 3DMark statistics from the sealed offline stage.

The source SQLite is opened read-only. A temporary narrow index avoids random
lookups of every original JSON record; only median contributors need excerpts.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import groupby
import json
import math
from pathlib import Path
import sqlite3

from app.infrastructure.ingestion.benchmark_common import canonical, file_hash, fingerprint

POLICY = "3dmark-compatible-local-median-v1"
PROVIDER = "3dmark"


def _q(values, probability):
    position = (len(values) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def compatible_statistics(rows):
    """Deduplicate result identities; conflicting duplicates do not vote."""
    results = defaultdict(list)
    for row in rows:
        results[(row["namespace"], row["external_result_id"])].append(row)
    accepted, conflicts, duplicates = [], [], 0
    for identity, observed in results.items():
        values = {row["score"] for row in observed}
        if len(values) != 1:
            conflicts.append({"result": list(identity), "values": sorted(values),
                              "source_value_ids": sorted(row["value_id"] for row in observed)})
            continue
        observed.sort(key=lambda row: row["value_id"])
        accepted.append(observed[0])
        duplicates += len(observed) - 1
    accepted.sort(key=lambda row: (row["score"], row["namespace"], row["external_result_id"], row["value_id"]))
    if not accepted:
        return None, [], conflicts
    values = [row["score"] for row in accepted]
    count = len(values)
    positions = sorted({(count - 1) // 2, count // 2})
    return {"sample_count": count, "independent_result_count": len(accepted),
            "qualified_source_value_count": sum(len(group) for group in results.values()),
            "duplicate_result_observations_removed": duplicates,
            "conflicting_result_identities_excluded": len(conflicts),
            "median": _q(values, .5), "mean": math.fsum(values) / count,
            "q1": _q(values, .25), "q3": _q(values, .75),
            "minimum": values[0], "maximum": values[-1],
            "median_contributors": [accepted[position] for position in positions],
            "source_UL_validity_counts": dict(Counter(row["UL_validity"] for row in accepted)),
            "source_identity_scopes": sorted({row["match_scope"] for row in accepted}),
            "quantile_method": "linear_interpolation_inclusive"}, accepted, conflicts


def _load_narrow(source, index, evidence_file, provenance_file):
    index.executescript("""
        CREATE TABLE run (id TEXT PRIMARY KEY, suite TEXT NOT NULL, comparison_group TEXT NOT NULL,
          version TEXT, software_version TEXT, namespace TEXT NOT NULL, result_id TEXT NOT NULL,
          validity TEXT NOT NULL, provenance_line INTEGER NOT NULL) WITHOUT ROWID;
        CREATE TABLE value (id TEXT PRIMARY KEY, run TEXT NOT NULL, metric TEXT NOT NULL,
          score REAL NOT NULL, subject TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE match (target TEXT NOT NULL, value TEXT NOT NULL, metric TEXT NOT NULL,
          scope TEXT NOT NULL, source_match TEXT NOT NULL, source_file TEXT, source_line INTEGER,
          identity_evidence TEXT, PRIMARY KEY(target,value)) WITHOUT ROWID;
        CREATE TABLE metric (id TEXT PRIMARY KEY, suite TEXT NOT NULL, category TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE target (id TEXT PRIMARY KEY, category TEXT NOT NULL) WITHOUT ROWID;
    """)
    counts = Counter()
    suites = {}
    for payload, in source.execute("SELECT payload FROM rows WHERE kind='benchmark_suites'"):
        row = json.loads(payload)
        if row["provider"] == PROVIDER:
            suites[row["id"]] = row
    metrics = {}
    for payload, in source.execute("SELECT payload FROM rows WHERE kind='benchmark_metrics'"):
        row = json.loads(payload)
        if row["suite_id"] in suites:
            metrics[row["id"]] = row
    index.executemany("INSERT INTO metric VALUES (?,?,?)", [(r["id"], r["suite_id"], r["subject_category"]) for r in metrics.values()])
    targets = {}
    for payload, in source.execute("SELECT payload FROM rows WHERE kind='benchmark_targets'"):
        row = json.loads(payload)
        targets[row["id"]] = row
    index.executemany("INSERT INTO target VALUES (?,?)", [(r["id"], r["category"]) for r in targets.values()])
    evidence_ids = set()

    def evidence_id(record):
        identity = fingerprint(record)
        if identity not in evidence_ids:
            evidence_file.write(canonical({"evidence_id": identity, "record": record}) + "\n")
            evidence_ids.add(identity)
        return identity

    run_query = """SELECT id, json_extract(payload,'$.suite_id'), json_extract(payload,'$.comparison_group'),
           json_extract(payload,'$.benchmark_version'), json_extract(payload,'$.software_version'),
           json_extract(payload,'$.result_namespace'), json_extract(payload,'$.external_result_id'),
           json_extract(payload,'$.validity_status'), json_extract(payload,'$.evidence_refs'),
           json_extract(payload,'$.configuration'), json_extract(payload,'$.source_url')
           FROM rows WHERE kind='benchmark_runs' AND json_extract(payload,'$.record_kind')='user_run'"""
    batch = []
    for row in source.execute(run_query):
        if row[1] not in suites:
            continue
        if not row[5] or not row[6]:
            raise ValueError("3DMark user result lacks its namespace or result identity")
        refs = json.loads(row[8])
        refs = refs.get("observations", refs.get("records", [])) if isinstance(refs, dict) else refs
        ids = [evidence_id(record) for record in refs]
        config = json.loads(row[9])
        counts["indexed_run_rows"] += 1
        line = counts["indexed_run_rows"]
        provenance_file.write(canonical({"source_run_id": row[0], "namespace": row[5], "result_id": row[6],
            "source_url": row[10], "UL_validity": row[7], "evidence_ids": ids,
            "source_hardware": {k: config[k] for k in ("cpu", "gpu", "gpu_count", "tested_storage_model", "detail_gpu_count", "detail_gpu_memory_gb", "source_test") if k in config},
            "raw_result_locator": {"result_id": row[6], "namespace": row[5], "suite_id": row[1]}}) + "\n")
        batch.append((*row[:8], line))
        if len(batch) == 2000:
            index.executemany("INSERT INTO run VALUES (?,?,?,?,?,?,?,?,?)", batch)
            batch = []
    index.executemany("INSERT INTO run VALUES (?,?,?,?,?,?,?,?,?)", batch)
    index.commit()
    print(f"3DMark aggregate: indexed run {counts['indexed_run_rows']:,}", flush=True)
    for table, sql, insert, test in [
        ("value", """SELECT id, json_extract(payload,'$.run_id'), json_extract(payload,'$.metric_id'),
           json_extract(payload,'$.value'), json_extract(payload,'$.subject_key')
           FROM rows WHERE kind='benchmark_values' AND json_extract(payload,'$.value_kind')='user_measured'
           AND json_extract(payload,'$.value_status')='valid' AND json_extract(payload,'$.validation_status')='passed'
           AND json_type(payload,'$.value') IN ('integer','real') AND json_extract(payload,'$.value')>0""",
         "INSERT INTO value VALUES (?,?,?,?,?)", lambda row: row[2] in metrics and math.isfinite(row[3])),
        ("match", """SELECT json_extract(payload,'$.target_id'), json_extract(payload,'$.value_id'),
           json_extract(payload,'$.metric_id'),json_extract(payload,'$.match_scope'),id,
           json_extract(payload,'$.match_evidence.source_record_file'),
           json_extract(payload,'$.match_evidence.source_line'),
           json_extract(payload,'$.match_evidence.original_identity')
           FROM rows WHERE kind='benchmark_target_matches' AND json_extract(payload,'$.match_status')='confirmed'""",
         "INSERT INTO match VALUES (?,?,?,?,?,?,?,?)", lambda row: row[2] in metrics),
    ]:
        batch = []
        for row in source.execute(sql):
            if not test(row):
                continue
            if table == "match":
                row = (*row[:7], evidence_id(json.loads(row[7])) if row[7] else None)
            batch.append(row)
            if len(batch) == 2000:
                index.executemany(insert, batch)
                counts[f"indexed_{table}_rows"] += len(batch)
                batch = []
        index.executemany(insert, batch)
        counts[f"indexed_{table}_rows"] += len(batch)
        index.commit()
        print(f"3DMark aggregate: indexed {table} {counts[f'indexed_{table}_rows']:,}", flush=True)
    counts["distinct_source_evidence_records"] = len(evidence_ids)
    return suites, metrics, targets, counts


def prepare_3dmark_aggregates(root: Path, source_stage_path: Path, destination_stage) -> dict:
    root, source_stage_path = Path(root).resolve(), Path(source_stage_path).resolve()
    if source_stage_path == destination_stage.path.resolve():
        raise ValueError("The aggregate stage must differ from the sealed source stage")
    output = destination_stage.path.parent / "3dmark-aggregates"
    output.mkdir(parents=True, exist_ok=True)
    index_path = output / "narrow-index.sqlite3"
    if index_path.exists():
        raise ValueError(f"An interrupted aggregate index already exists: {index_path}")
    source = sqlite3.connect(source_stage_path.as_uri() + "?mode=ro&immutable=1", uri=True)
    source.execute("PRAGMA query_only=ON")
    source.execute("PRAGMA cache_size=-131072")
    index = sqlite3.connect(index_path)
    index.execute("PRAGMA journal_mode=OFF")
    index.execute("PRAGMA synchronous=OFF")
    index.execute("PRAGMA cache_size=-131072")
    index.execute("PRAGMA temp_store=FILE")
    before = (source_stage_path.stat().st_size, source_stage_path.stat().st_mtime_ns)
    try:
        seal_path = source_stage_path.parent / "offline-preflight.json"
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        source_sha = file_hash(source_stage_path)
        if source_sha != seal["stage_sha256"]:
            raise ValueError("The previous source stage differs from its sealed preflight SHA256")
        source_key = str(source_stage_path.relative_to(root)) if source_stage_path.is_relative_to(root) else str(source_stage_path)
        destination_stage.register_input(seal_path)
        copied_inputs = 0
        for path, digest, size in source.execute("SELECT path,sha,bytes FROM inputs"):
            if "data/benchmarks/3dmark/" not in path.replace("\\", "/").lower():
                continue
            current = destination_stage.connection.execute("SELECT sha,bytes FROM inputs WHERE path=?", (path,)).fetchone()
            if current and current != (digest, size):
                raise ValueError(f"Source input registration changed: {path}")
            destination_stage.connection.execute("INSERT OR IGNORE INTO inputs VALUES (?,?,?)", (path, digest, size))
            copied_inputs += 1
        evidence_path, provenance_path = output / "source-evidence.jsonl", output / "result-provenance.jsonl"
        with evidence_path.open("w", encoding="utf-8") as evidence_file, provenance_path.open("w", encoding="utf-8") as provenance_file:
            suites, metrics, targets, counts = _load_narrow(source, index, evidence_file, provenance_file)
        counts["copied_frozen_source_input_registrations"] = copied_inputs
        query = """SELECT m.target,r.suite,r.comparison_group,v.metric,r.version,r.software_version,
          r.namespace,r.result_id,r.id,r.validity,v.id,v.score,m.scope,m.source_match,
          r.provenance_line,m.source_file,m.source_line,m.identity_evidence
          FROM match m JOIN value v ON v.id=m.value AND v.metric=m.metric
          JOIN run r ON r.id=v.run JOIN metric d ON d.id=v.metric AND d.suite=r.suite
          JOIN target t ON t.id=m.target AND t.category=d.category
          WHERE r.validity<>'invalid' AND d.category IN ('CPU','GPU','Storage')
          ORDER BY m.target,r.suite,r.comparison_group,v.metric,r.version,r.software_version,
                   r.namespace,r.result_id,v.id"""
        coverage, by_suite, by_metric, run_keys = defaultdict(set), defaultdict(set), defaultdict(set), set()
        stats_path, members_path = output / "statistics.jsonl", output / "group-members.jsonl"
        with stats_path.open("w", encoding="utf-8") as stats_file, members_path.open("w", encoding="utf-8") as members_file:
            for group, rows in groupby(index.execute(query), lambda row: tuple(row[:6])):
                target_id, suite_id, comparison_group, metric_id, benchmark_version, software_version = group
                rows = list(rows)
                members = [{"namespace": row[6], "external_result_id": row[7], "run_id": row[8],
                            "UL_validity": row[9], "value_id": row[10], "score": row[11],
                            "match_scope": row[12], "source_match_id": row[13],
                            "result_provenance_line": row[14], "source_match_file": row[15],
                            "source_match_line": row[16], "identity_evidence_id": row[17]} for row in rows]
                statistics, accepted, conflicts = compatible_statistics(members)
                if statistics is None:
                    counts["groups_without_nonconflicting_samples"] += 1
                    continue
                target = targets[target_id]
                key, category = target["target_key"], target["category"]
                if destination_stage.target_id(key) != target_id:
                    raise ValueError("Canonical target identity changed between source and aggregate stage")
                suite, metric = suites[suite_id], metrics[metric_id]
                destination_stage.put("benchmark_suites", suite, merge=True)
                destination_stage.put("benchmark_metrics", metric, merge=True)
                dims = {"target_id": key, "suite_id": suite_id, "suite_code": suite["suite_code"],
                        "variant": suite["variant"], "comparison_group": comparison_group,
                        "benchmark_version": benchmark_version, "software_version": software_version}
                run_group = fingerprint(dims)
                group_id = fingerprint({**dims, "metric_id": metric_id, "policy_version": POLICY})
                median_evidence = statistics.pop("median_contributors")
                group_member_line = counts["aggregate_values"] + 1
                members_file.write(canonical({"group_id": group_id, "source_stage_file": source_key,
                    "source_stage_sha256": source_sha, "group_filter": {**dims, "metric_id": metric_id},
                    "samples": accepted, "conflicting_results_excluded": conflicts}) + "\n")
                metadata = {**statistics, "group_id": group_id, "target_id": key,
                    "category": category, "storage_type": target.get("storage_type"),
                    "metric_code": metric["metric_code"], "comparison_dimensions": dims,
                    "statistic": "median_of_distinct_positive_passed_user_results", "policy_version": POLICY,
                    "source_stage_file": source_key, "source_stage_sha256": source_sha,
                    "member_index_file": str(members_path.relative_to(root)) if members_path.is_relative_to(root) else str(members_path),
                    "member_index_line": group_member_line, "median_source_evidence": median_evidence,
                    "result_provenance_file": str(provenance_path), "source_evidence_dictionary": str(evidence_path),
                    "original_stage_not_required_to_replay_members": True,
                    "sampling_bias": "score_descending_public_query_windows_not_random_population",
                    "not_normal_stock_performance_population_mean": True,
                    "UL_unverified_results_are_not_promoted_to_source_valid": True,
                    "recommendation_enabled": False, "individual_user_rows_imported": False}
                stats_file.write(canonical(metadata) + "\n")
                run_id = destination_stage.run(PROVIDER, f"aggregate:{POLICY}:{run_group}", suite_id=suite_id,
                    record_kind="derived_aggregate", result_namespace="3dmark-local-compatible-statistics",
                    external_result_id=run_group, benchmark_version=benchmark_version, software_version=software_version,
                    comparison_group=comparison_group, source_url="https://www.3dmark.com/",
                    configuration={"local_target_key": key, "source_device_configuration_validation_retained": True},
                    validity_status="valid", detail_state="partial",
                    evidence_refs={"source_stage_file": source_key, "source_stage_sha256": source_sha,
                                   "source_rows_retained_in_files": True, "aggregate_group": run_group},
                    source_metadata={"policy_version": POLICY, "calculation_validity_not_UL_user_result_validity": True,
                        "aggregate_computation_complete": True, "complete_source_result_details_not_required_or_inferred": True,
                        "recommendation_enabled": False, "not_an_individual_user_measurement": True,
                        "sampling_bias": metadata["sampling_bias"], "member_groups": [group_id]})
                vid = destination_stage.value(run_id, metric_id, "target:" + key,
                    source_model_name=target["name"], value=statistics["median"],
                    original_unit=metric.get("unit"), raw_value_text=repr(statistics["median"]),
                    value_status="valid", value_kind="derived_statistic", validation_status="passed",
                    local_target_id=target_id, sample_count=statistics["sample_count"], calculation_metadata=metadata)
                scope = "exact_cpu_model_source_statistics" if category == "CPU" else "gpu_chip_reference_statistics_configuration_qualifications_retained" if category == "GPU" else "tested_drive_model_capacity_source_statistics"
                destination_stage.match(PROVIDER, key, vid, metric_id, scope,
                    match_method="confirmed_positive_source_values_compatible_group_distinct_result_median",
                    match_evidence={"source_identity_scopes": statistics["source_identity_scopes"],
                        "source_UL_validity_counts": statistics["source_UL_validity_counts"],
                        "sample_count": statistics["sample_count"], "original_source_matches_retained_in_member_index": True,
                        "source_stage_file": source_key, "member_group_id": group_id,
                        "not_exact_retail_GPU_board_measurement": category == "GPU"},
                    prepared_record_key=group_id)
                coverage[category].add(key)
                by_suite[(suite_id, category)].add(key)
                by_metric[(metric_id, category)].add(key)
                run_keys.add(run_group)
                counts["aggregate_values"] += 1
                counts["distinct_qualified_metric_samples"] += statistics["sample_count"]
                counts["duplicate_observations_removed"] += statistics["duplicate_result_observations_removed"]
                counts["conflicting_result_identities_excluded"] += statistics["conflicting_result_identities_excluded"]
                if counts["aggregate_values"] % 1000 == 0:
                    destination_stage.commit()
                    print(f"3DMark aggregate: {counts['aggregate_values']:,} compatible metric groups", flush=True)
        destination_stage.commit()
        after = (source_stage_path.stat().st_size, source_stage_path.stat().st_mtime_ns)
        if before != after:
            raise ValueError("The sealed source stage changed during aggregation")
        coverage_details = {}
        for category in ("CPU", "GPU", "Storage"):
            all_targets = [r for r in targets.values() if r["category"] == category]
            selected = [r for r in all_targets if r["target_key"] in coverage[category]]
            products = lambda rows: {p for row in rows for p in row["spec_snapshot"]["product_ids"]}
            coverage_details[category] = {"covered_targets": len(selected), "total_targets": len(all_targets),
                "covered_products": len(products(selected)), "total_products": len(products(all_targets))}
        summary = {"provider": PROVIDER, "policy_version": POLICY,
            "counts": {**dict(counts), "derived_aggregate_runs": len(run_keys),
                       "derived_statistic_values": counts["aggregate_values"], "user_measured_rows_imported": 0},
            "coverage": coverage_details, "coverage_targets": {k: sorted(v) for k, v in coverage.items()},
            "by_suite": [{"suite": suites[suite]["variant"], "category": category, "covered_targets": len(values)} for (suite, category), values in sorted(by_suite.items())],
            "by_metric": [{"suite": suites[metrics[metric]["suite_id"]]["variant"], "metric": metrics[metric]["metric_code"], "category": category, "covered_targets": len(values)} for (metric, category), values in sorted(by_metric.items())],
            "source_stage_file": source_key, "source_stage_sha256": source_sha,
            "source_stage_opened_read_only": True, "source_stage_unchanged": True,
            "raw_results_retained_in_files": True, "recommendation_enabled": False,
            "display_selections_created": 0, "statistics_file": str(stats_path), "member_index_file": str(members_path)}
        summary["result_provenance_file"] = str(provenance_path)
        summary["source_evidence_dictionary"] = str(evidence_path)
        (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return summary
    finally:
        source.close()
        index.close()
        if index_path.exists():
            index_path.unlink()
