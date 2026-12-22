"""One traceable real-sample median per local Blender rendering target."""
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
from typing import TYPE_CHECKING

from app.infrastructure.ingestion.benchmark_common import canonical, fingerprint, positive, stable_id

if TYPE_CHECKING:
    from app.infrastructure.ingestion.benchmark_common import Stage

SNAPSHOT = Path("data/benchmarks/Blender/20261020")
RAW_NAME = "opendata-2026-10-20-000000+0000.jsonl"
SOURCE_SHA256 = "c48b49eaa8dd35365fcbca2213df5dc083baa18f50551b4c20df6511b7e9133a"
GPU_BACKENDS = {"CUDA", "OPTIX", "OPENCL", "HIP", "HIPRT", "METAL", "ONEAPI"}
POLICY = "single-compatible-workload-real-median-v1"


def expanded_tests(record):
    data = record.get("data", [])
    if isinstance(data, dict):
        for index, scene in enumerate(data.get("scenes", [])):
            info = {key: value for key, value in scene.items() if key != "stats"}
            info["label"] = scene.get("label", scene.get("name"))
            yield index, {**data, "scene": info, "stats": scene.get("stats", {})}
    else:
        yield from enumerate(data)


def tested_devices(test):
    """Repeated CPU core names do not prove multiple sockets; inventory is not tested GPU."""
    device = test.get("device_info", {})
    backend = str(device.get("device_type", "UNKNOWN")).upper()
    category = "CPU" if backend == "CPU" else "GPU" if backend in GPU_BACKENDS else "Unknown"
    compute = [{"name": item, "type": backend} if isinstance(item, str) else item
               for item in device.get("compute_devices", [])]
    names = sorted({str(item.get("name", "")).strip() for item in compute} - {""})
    sockets = test.get("system_info", {}).get("num_cpu_sockets")
    if category == "CPU":
        single = (len(names) == 1 and sockets == 1 and not isinstance(sockets, bool)
                  and all(str(item.get("type", "CPU")).upper() == "CPU" for item in compute))
    else:
        single = (category == "GPU" and len(compute) == 1 and len(names) == 1
                  and str(compute[0].get("type", backend)).upper() in GPU_BACKENDS)
    return category, backend, names, single


def comparison_dimensions(test, category, backend):
    blender, script = test.get("blender_version", {}), test.get("benchmark_script", {})
    launcher, scene = test.get("benchmark_launcher", {}), test.get("scene", {})
    return {
        "category": category, "backend": backend,
        "blender_version": blender.get("version", blender.get("label")),
        "blender_build_hash": blender.get("build_hash"), "blender_checksum": blender.get("checksum"),
        "script_version": script.get("label"), "script_checksum": script.get("checksum"),
        "launcher_version": launcher.get("label"), "launcher_checksum": launcher.get("checksum"),
        "scene_name": scene.get("label", scene.get("name")), "scene_checksum": scene.get("checksum"),
        "single_device_confirmed": True,
        "cpu_sockets": test.get("system_info", {}).get("num_cpu_sockets") if category == "CPU" else None,
    }


@dataclass
class Workload:
    target_key: str
    category: str
    metric: str
    dimensions: dict
    values: array = field(default_factory=lambda: array("d"))
    source_lines: array = field(default_factory=lambda: array("I"))
    test_indices: array = field(default_factory=lambda: array("I"))
    submissions: set = field(default_factory=set)
    source_matches: dict = field(default_factory=dict)
    date_min: str | None = None
    date_max: str | None = None

    def add(self, value, line_number, test_index, submission, match):
        self.values.append(value)
        self.source_lines.append(line_number)
        self.test_indices.append(test_index)
        self.submissions.add(submission["id"])
        self.source_matches[match["source_name"]] = match
        date = submission.get("created_at")
        if date:
            self.date_min = min(self.date_min, date) if self.date_min else date
            self.date_max = max(self.date_max, date) if self.date_max else date

    @property
    def group_id(self):
        return "blender-aggregate-" + fingerprint([self.target_key, self.metric, self.dimensions])

    def summary(self):
        ordered = sorted(range(len(self.values)), key=self.values.__getitem__)
        values = [self.values[index] for index in ordered]
        def quantile(q):
            offset = (len(values) - 1) * q
            lower, upper = math.floor(offset), math.ceil(offset)
            return values[lower] + (values[upper] - values[lower]) * (offset - lower)
        middle = [ordered[len(values) // 2]] if len(values) % 2 else [ordered[len(values) // 2 - 1], ordered[len(values) // 2]]
        return {
            "group_id": self.group_id, "target_id": self.target_key, "category": self.category,
            "metric": self.metric, "comparison_dimensions": self.dimensions,
            "sample_count": len(values), "unique_submission_count": len(self.submissions),
            "median": statistics.median(values), "mean": statistics.fmean(values),
            "q1": quantile(.25), "q3": quantile(.75), "min": values[0], "max": values[-1],
            "date_min": self.date_min, "date_max": self.date_max,
            "source_names": sorted(self.source_matches),
            "source_matches": [self.source_matches[name] for name in sorted(self.source_matches)],
            "median_source_positions": [{"source_line": self.source_lines[index],
                                         "test_index": self.test_indices[index],
                                         "value": self.values[index]} for index in middle],
        }


def native_backends(target):
    vendors = {str(product.get("raw_record", {}).get("chipset_manufacturer", "")).upper()
               for product in target.get("raw_products", [])}
    if vendors == {"NVIDIA"}:
        return ("OPTIX", "CUDA", "OPENCL", "METAL")
    if vendors == {"AMD"}:
        return ("HIPRT", "HIP", "METAL", "OPENCL", "CUDA")
    if vendors == {"INTEL"}:
        return ("ONEAPI", "OPENCL", "CUDA")
    return ()


def choose_workload(groups, target):
    """Pick by workload identity and sample support, never by the measured score."""
    modern = [group for group in groups if group.metric == "samples_per_minute"]
    candidates = modern or groups
    preferred_scene = "monster" if modern else "bmw27"
    preferred = [group for group in candidates if group.dimensions["scene_name"] == preferred_scene]
    if preferred:
        candidates = preferred
    else:
        scene_counts = Counter()
        for group in candidates:
            scene_counts[group.dimensions["scene_name"]] += len(group.values)
        scene = min(scene_counts, key=lambda name: (-scene_counts[name], str(name)))
        candidates = [group for group in candidates if group.dimensions["scene_name"] == scene]
    for backend in native_backends(target):
        native = [group for group in candidates if group.dimensions["backend"] == backend]
        if native:
            candidates = native
            break
    threshold = next(n for n in (5, 3, 1) if any(len(group.values) >= n for group in candidates))
    supported = [group for group in candidates if len(group.values) >= threshold]
    def version_key(group):
        digits = [int(value) for value in re.findall(r"\d+", str(group.dimensions["blender_version"]))[:3]]
        return tuple(digits + [0] * (3 - len(digits)))
    chosen = max(supported, key=lambda group: (version_key(group), len(group.values), group.group_id))
    return chosen, {
        "policy_version": POLICY, "preferred_scene": preferred_scene,
        "native_backend_priority": list(native_backends(target)), "sample_count_threshold": threshold,
        "candidate_compatible_groups": len(groups),
        "rule": "positive modern SPM before legacy time; preferred common scene then best-supported available scene; observed native backend; latest numeric version among compatible groups with >=5 observations, else >=3, else >=1; same-version ties by sample count and deterministic group identity, never score",
        "cross_version_or_scene_ranking_allowed": False,
    }


def median_evidence(raw, summaries):
    by_line = defaultdict(set)
    for summary in summaries:
        for position in summary["median_source_positions"]:
            by_line[position["source_line"]].add(position["test_index"])
    excerpts = {}
    last_line = max(by_line, default=0)
    for line_number, line in enumerate(raw.open("rb"), 1):
        if line_number in by_line:
            record = json.loads(line)
            tests = dict(expanded_tests(record))
            for index in by_line[line_number]:
                test = tests[index]
                excerpts[(line_number, index)] = {
                    "source_line": line_number, "test_index": index,
                    "source_line_sha256": hashlib.sha256(line).hexdigest(),
                    "submission_id": record["id"], "created_at": record.get("created_at"),
                    "schema_version": record.get("schema_version"), "timestamp": test.get("timestamp"),
                    "device_info": test.get("device_info"),
                    "system_cpu_sockets": test.get("system_info", {}).get("num_cpu_sockets"),
                    "stats": test.get("stats"), "blender_version": test.get("blender_version"),
                    "scene": test.get("scene"), "benchmark_script": test.get("benchmark_script"),
                }
        if line_number >= last_line:
            break
    return excerpts


def prepare_blender(root: Path, stage: "Stage") -> dict:
    folder = root / SNAPSHOT
    evidence_file = folder / "preparation/local-coverage-20261021/normalization-evidence.jsonl"
    raw = folder / "raw" / RAW_NAME
    stage.register_input(evidence_file)
    stage.register_input(raw)
    lookup = defaultdict(list)
    for line in evidence_file.open(encoding="utf-8"):
        match = json.loads(line)
        target = stage.targets_by_key[match["target_id"]]
        if match["scope"] != "unconfirmed_cpu_revision":
            lookup[(target["category"], match["source_name"])].append(match)
    counts, groups, digest = Counter(), {}, hashlib.sha256()
    for line_number, line in enumerate(raw.open("rb"), 1):
        digest.update(line)
        record = json.loads(line)
        counts["source_submissions"] += 1
        for test_index, test in expanded_tests(record):
            counts["source_scene_tests"] += 1
            category, backend, names, single = tested_devices(test)
            matches = {match["target_id"]: match for name in names for match in lookup.get((category, name), [])}
            if not matches:
                continue
            counts["matched_scene_tests"] += 1
            stats = test.get("stats", {})
            if not single or stats.get("result") not in (None, "OK"):
                counts["excluded_multidevice_or_failed_scenes"] += 1
                continue
            metric = "samples_per_minute" if positive(stats.get("samples_per_minute")) else "total_render_time" if positive(stats.get("total_render_time")) else None
            if metric is None:
                counts["excluded_no_positive_metric"] += 1
                continue
            dimensions = comparison_dimensions(test, category, backend)
            for target_key, match in matches.items():
                key = (target_key, metric, canonical(dimensions))
                if key not in groups:
                    groups[key] = Workload(target_key, category, metric, dimensions)
                groups[key].add(stats[metric], line_number, test_index, record, match)
            counts["accepted_source_scenes"] += 1
        if line_number % 100000 == 0:
            print(f"Blender aggregate scan {line_number:,} submissions; {len(groups):,} compatible groups", flush=True)
    if digest.hexdigest() != SOURCE_SHA256:
        raise ValueError("Blender raw snapshot differs from the approved immutable copy")
    by_target = defaultdict(list)
    for group in groups.values():
        by_target[group.target_key].append(group)
    summaries = []
    for key in sorted(by_target):
        selected, policy = choose_workload(by_target[key], stage.targets_by_key[key])
        summaries.append({**selected.summary(), "selection_policy": policy})
    excerpts = median_evidence(raw, summaries)
    suite_id = stage.suite("blender", "blender_open_data", "cycles", "Blender Open Data Cycles", "render_device",
                           "One real-sample workload median per local target; rendering display only.")
    metrics, coverage = {}, defaultdict(set)
    for summary in summaries:
        key, category, code = summary["target_id"], summary["category"], summary["metric"]
        dims = summary["comparison_dimensions"]
        unit, direction = ("samples/min", "higher_better") if code == "samples_per_minute" else ("s", "lower_better")
        if (category, code) not in metrics:
            metrics[(category, code)] = stage.metric(suite_id, f"{category.lower()}_{code}", code.replace("_", " "), unit, direction, category, "render")
        metric_id = metrics[(category, code)]
        positions = summary["median_source_positions"]
        for position in positions:
            assert excerpts[(position["source_line"], position["test_index"])]["stats"][code] == position["value"]
        refs = {"source_file": raw.relative_to(root).as_posix(), "source_sha256": SOURCE_SHA256,
                "group_filter": dims, "source_names": summary["source_names"],
                "median_source_rows": [excerpts[(position["source_line"], position["test_index"])] for position in positions]}
        group_key = "blender-workload-" + fingerprint(dims)
        run_id = stage.run("blender", f"representative:{POLICY}:{key}", suite_id=suite_id,
            record_kind="derived_aggregate", result_namespace="blender-open-data-aggregate",
            external_result_id=summary["group_id"], benchmark_version=dims["script_version"],
            software_version=dims["blender_version"], comparison_group=group_key,
            source_url="https://opendata.blender.org/", render_backend=dims["backend"],
            scene_name=dims["scene_name"], scene_checksum=dims["scene_checksum"],
            blender_build_hash=dims["blender_build_hash"], benchmark_script_version=dims["script_version"],
            benchmark_script_checksum=dims["script_checksum"], benchmark_launcher_version=dims["launcher_version"],
            benchmark_launcher_checksum=dims["launcher_checksum"],
            configuration={"single_device_confirmed": True, "cpu_sockets": dims["cpu_sockets"],
                           "system_device_inventory_used_for_identity": False},
            validity_status="valid", detail_state="complete", evidence_refs=refs,
            source_metadata={"policy_version": POLICY, "recommendation_enabled": False,
                             "not_a_single_user_run": True, "full_user_result_rows_imported": False,
                             "median_evidence_excerpt_count": len(positions)})
        metadata = {**summary, "statistic": "median_of_raw_values", "mean_and_quartiles_are_supplementary": True,
                    "quantile_method": "linear_interpolation_inclusive", "recommendation_enabled": False,
                    "different_workloads_not_directly_comparable": True}
        value_id = stage.value(run_id, metric_id, "target:" + key, source_model_name=stage.targets_by_key[key]["name"],
            value=summary["median"], original_unit=unit, raw_value_text=repr(summary["median"]),
            value_status="valid", value_kind="derived_statistic", validation_status="passed",
            local_target_id=stage.target_id(key), sample_count=summary["sample_count"], calculation_metadata=metadata)
        source_matches = summary["source_matches"]
        scope = "exact_cpu_model" if category == "CPU" else "gpu_chip_family_reference" if any(not match.get("gpu_subvariant_confirmed") for match in source_matches) else "gpu_chip_explicit_memory" if all(match.get("source_memory_gb") is not None for match in source_matches) else "gpu_chip_only"
        match_id = stage.match("blender", key, value_id, metric_id, scope,
            match_method="audited_identity_single_device_raw_workload_median",
            match_evidence={"source_matches": source_matches, "single_device_confirmed": True,
                            "physical_board_partner_product_confirmed": False,
                            "memory_capacity_confirmed": category == "GPU" and scope == "gpu_chip_explicit_memory",
                            "memory_type_confirmed": False, "sample_count": summary["sample_count"]},
            prepared_record_key=summary["group_id"])
        stage.put("benchmark_selections", {
            "id": stable_id("blender-render-selection", key), "target_id": stage.target_id(key),
            "metric_id": metric_id, "target_match_id": match_id, "usage_role": "render_display",
            "recommendation_enabled": False, "is_current": True, "selection_policy": POLICY,
            "policy_version": POLICY, "selection_reason": "Raw-sample median from one explicitly labelled compatible workload; not a cross-version ranking",
            "import_id": stage.batch_ids["blender"]})
        coverage[f"{category}_{code}"].add(key)
        counts[f"representatives_{category}"] += 1
        counts[f"representatives_{code}"] += 1
        counts[f"selected_sample_threshold_{summary['selection_policy']['sample_count_threshold']}"] += 1
    output = stage.path.parent / "blender-aggregates"
    output.mkdir(parents=True, exist_ok=True)
    selected_file = output / "selected-representatives.jsonl"
    selected_file.write_text("".join(json.dumps(summary, ensure_ascii=False) + "\n" for summary in summaries), encoding="utf-8")
    return {
        "provider": "blender", "policy_version": POLICY, "source_sha256": digest.hexdigest(),
        "counts": {**dict(counts), "compatible_candidate_groups": len(groups),
                   "derived_aggregate_runs": len(summaries), "derived_statistic_values": len(summaries),
                   "render_display_selections": len(summaries), "user_measured_rows_imported": 0},
        "coverage_targets": {key: sorted(values) for key, values in coverage.items()},
        "coverage_counts": {key: len(values) for key, values in coverage.items()},
        "representative_file": str(selected_file.relative_to(root)) if selected_file.is_relative_to(root) else str(selected_file),
        "recommendation_enabled": False, "source_raw_retained": True,
        "source_mapping_sha256": hashlib.sha256(evidence_file.read_bytes()).hexdigest(),
        "cross_version_or_scene_ranking_allowed": False,
    }
