"""Serial, source-bound K3 ABBYY supplements; no network, UI, DB or engine fallback."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from .contracts import SourceRegion, canonical_json, file_sha256, identity, source_path, write_jsonl
from . import extractors
from .ocr_provider import cache_policy
from .telemetry import record_run

VERSION = "k3-abbyy-source-audited-language:v1"
LANGUAGE_AUDIT = "data/knowledge/reports/language-audit-20261024/language-classification.jsonl"
LANGUAGES = {"en":"English", "zh-Hans":"ChinesePRC English", "zh-Hant":"ChineseTaiwan English", "ja":"Japanese English"}
PROFILE = {"ocr_provider":"abbyy", "render_dpi":300, "header_rows":0}


def _rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def _save(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(canonical_json(value)+"\n",encoding="utf-8")


def _batch(root, batch):
    root = Path(root).resolve()
    batch = Path(batch)
    batch = (batch if batch.is_absolute() else root/batch).resolve()
    if not batch.is_relative_to(root/"data/knowledge/batches") or not batch.is_dir():
        raise ValueError("K3 OCR output must be an existing knowledge batch")
    for name in ["prepared/documents","prepared/ocr-supplements","artifacts/ocr-cache","metadata/ocr-plans","reports/ocr-runs"]:
        if not (batch/name).resolve().is_relative_to(batch):
            raise ValueError("OCR output/cache path leaves batch")
    return root, batch


def _local(batch, relative):
    key = Path(relative)
    if key.is_absolute() or ".." in key.parts:
        raise ValueError("Unsafe batch artifact path")
    path = (batch/key).resolve()
    if not path.is_relative_to(batch):
        raise ValueError("Batch artifact escapes root")
    return path


def _language_index(root):
    path = root/LANGUAGE_AUDIT
    if not path.resolve().is_relative_to(root/"data/knowledge/reports"):
        raise ValueError("Language audit leaves knowledge reports")
    if not path.is_file():
        return {}, None
    digest = file_sha256(path)
    index = defaultdict(list)
    for number, row in enumerate(_rows(path),1):
        hashes = {row.get("source_sha256")}
        hashes.update(x.get("sha256") for x in row.get("source_artifacts",[]) if x.get("kind")=="pdf")
        for sha in hashes-{None}:
            index[sha].append({"record":row,"line":number,"file":LANGUAGE_AUDIT,"sha256":digest})
    return dict(index), digest


def _language_for(sha, index):
    evidence = index.get(sha,[])
    refs = [{"file":x["file"],"sha256":x["sha256"],"line":x["line"],
             "unit_id":x["record"].get("unit_id"),"languages_present":x["record"].get("languages_present"),
             "needs_review":x["record"].get("needs_review")} for x in evidence]
    if not evidence:
        return None, "no_matching_reviewed_language_SHA", refs
    choices = set()
    for item in evidence:
        row = item["record"]
        if row.get("needs_review") is not False or row.get("eligible_for_language_statistics") is False:
            return None,"source_language_review_pending",refs
        languages = row.get("languages_present") or ([row["primary_language"]] if row.get("primary_language") else [])
        if len(languages)!=1:
            return None,"multilingual_source_requires_page_language_review",refs
        choices.add(languages[0])
    if len(choices)!=1:
        return None,"conflicting_reviewed_source_languages",refs
    language = next(iter(choices))
    if language not in LANGUAGES:
        return None,"reviewed_language_not_supported_by_explicit_ABBYY_mapping",refs
    return language,None,refs


def _native_ready(batch):
    tasks_path = _local(batch,"metadata/plan/parse-tasks.jsonl")
    summary_path = _local(batch,"prepared/parse-summary.json")
    if not tasks_path.is_file() or not summary_path.is_file():
        raise ValueError("Native parsing is incomplete: tasks and final parse-summary are required")
    tasks = _rows(tasks_path)
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    expected = {x["source_sha256"] for x in tasks}
    folder = batch/"prepared/documents"
    actual = {x.name for x in folder.iterdir() if x.is_dir()}
    if len(expected)!=len(tasks) or summary.get("documents")!=len(tasks) or actual!=expected:
        raise ValueError("Native parsing is incomplete: summary/tasks/document set differs")
    required = {"document.json","pages.jsonl","elements.jsonl","tables.jsonl","figures.jsonl","ocr_queue.jsonl","language-profile.json","body-text.txt"}
    for task in tasks:
        directory = _local(batch,"prepared/documents/"+task["source_sha256"])
        checkpoint_path = directory/"checkpoint.json"
        if not checkpoint_path.is_file() or not checkpoint_path.resolve().is_relative_to(batch):
            raise ValueError("Native document checkpoint is missing or unsafe")
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        entries = checkpoint.get("files",[])
        names = {x["file"] for x in entries}
        if len(names)!=len(entries) or not required.issubset(names):
            raise ValueError("Native document checkpoint does not cover required records")
        for row in entries:
            path = _local(batch,(directory.relative_to(batch)/row["file"]).as_posix())
            if not path.is_file() or file_sha256(path)!=row["sha256"]:
                raise ValueError("Native checkpoint artifact is missing or changed")
        document = json.loads((directory/"document.json").read_text(encoding="utf-8"))
        if document["source_sha256"]!=task["source_sha256"] or document["document_id"]!=task["document_id"]:
            raise ValueError("Native document/task identity mismatch")
    return {"tasks_sha256":file_sha256(tasks_path),"parse_summary_sha256":file_sha256(summary_path),
            "documents":len(tasks),"expected_queue_items":summary.get("counts",{}).get("ocr_queue")}


def prepare_ocr_plan(root, batch):
    """Freeze all current native queues; root orchestrator ensures native batch is finished."""
    root,batch = _batch(root,batch)
    folder = batch/"prepared/documents"
    if not folder.is_dir():
        raise ValueError("No native document cache exists")
    native_completion = _native_ready(batch)
    language_index, language_sha = _language_index(root)
    from . import abbyy_ocr, abbyy_tables
    implementation = {"runner":file_sha256(Path(__file__)),"extractors":file_sha256(Path(extractors.__file__)),
                      "abbyy":file_sha256(Path(abbyy_ocr.__file__)),"abbyy_tables":file_sha256(Path(abbyy_tables.__file__))}
    plan = []
    seen = set()
    for directory in sorted(folder.iterdir()):
        if not directory.is_dir() or not (directory/"ocr_queue.jsonl").is_file():
            continue
        if directory.is_symlink() or not directory.resolve().is_relative_to(folder.resolve()):
            raise ValueError("Native document cache leaves owned batch")
        queues = _rows(directory/"ocr_queue.jsonl")
        if not queues:
            continue
        document = json.loads((directory/"document.json").read_text(encoding="utf-8"))
        pages = {x["page_number"]:x for x in _rows(directory/"pages.jsonl")}
        native = {name:file_sha256(directory/name) for name in ["document.json","pages.jsonl","ocr_queue.jsonl"]}
        language, language_issue, evidence = _language_for(document["source_sha256"],language_index)
        integrity_error = None
        try:
            path = source_path(root,document["source_path"])
            if not path.is_file() or file_sha256(path)!=document["source_sha256"] or document["document_version"]!="sha256:"+document["source_sha256"]:
                raise ValueError("Native source SHA/version mismatch")
        except (ValueError,OSError,KeyError) as error:
            integrity_error = str(error)
        for queue in queues:
            if queue["queue_id"] in seen:
                raise ValueError("Duplicate native OCR queue identity")
            seen.add(queue["queue_id"])
            record = {"queue_id":queue["queue_id"],"document_id":document["document_id"],"document_version":document["document_version"],
                      "source_path":document["source_path"],"source_sha256":document["source_sha256"],
                      "reason":queue.get("reason"),"source_regions":queue.get("source_regions",[]),
                      "native_document_dir":directory.relative_to(batch).as_posix(),"native_files":native,
                      "native_completion":native_completion,
                      "language":language,"language_evidence":evidence,"language_audit_sha256":language_sha,
                      "profile":{**PROFILE,"ocr_language":language},"implementation":implementation,
                      "runner_version":VERSION,"status":"ready","skip_reason":None,
                      "review_status":"pending","facts_approved":False,"eligible_for_import":False}
            try:
                regions = [SourceRegion.model_validate(x) for x in record["source_regions"]]
                if len(regions)!=1 or regions[0].coordinate_space!="cropbox_rotated_display" or regions[0].source_sha256!=document["source_sha256"]:
                    raise ValueError("OCR queue has no single source-bound PDF region")
                number = regions[0].page_number
                record["page_number"] = number
                page = pages[number]
                if queue.get("source_sha256")!=document["source_sha256"] or queue.get("document_id")!=document["document_id"]:
                    raise ValueError("Queue/document identity mismatch")
                record["native_figure_count"] = page.get("figure_count",0)
                if integrity_error:
                    raise ValueError(integrity_error)
                if document.get("format")!="pdf":
                    record.update(status="skip_unsupported_source_format",skip_reason="only_PDF_whole_page_supplements_enabled")
                elif queue.get("reason")=="raster_region_without_native_text":
                    record.update(status="pending_visual_scope_review",skip_reason="raster_region_does_not_prove_scanned_text_or_table")
                elif queue.get("reason")=="short_or_empty_native_text" and not page.get("figure_count",0):
                    record.update(status="skip_no_raster_or_vector_page",skip_reason="short_vector_or_blank_page_not_sent_to_OCR")
                elif queue.get("reason") not in {"native_encoding_failure","short_or_empty_native_text"}:
                    record.update(status="pending_route_review",skip_reason="unsupported_explicit_queue_reason")
                elif regions[0].bbox_norm != [0,0,1,1]:
                    record.update(status="pending_route_review",skip_reason="whole_page_reason_has_non_whole_page_region")
                elif language_issue:
                    record.update(status="pending_language_review",skip_reason=language_issue)
            except (ValueError,KeyError,TypeError) as error:
                record.update(status="blocked_source_integrity",skip_reason=str(error))
            record["config_fingerprint"] = hashlib.sha256(canonical_json(record).encode("utf-8")).hexdigest()
            plan.append(record)
    plan.sort(key=lambda x:x["queue_id"])
    if native_completion["expected_queue_items"] is not None and len(plan)!=native_completion["expected_queue_items"]:
        raise ValueError("Native OCR queue total differs from final parse-summary")
    plan_id = identity("ocr-plan",plan).split(":")[-1]
    archived = batch/"metadata/ocr-plans"/(plan_id+".jsonl")
    if not archived.exists():
        write_jsonl(archived,plan)
    write_jsonl(batch/"metadata/ocr-plan.jsonl",plan)
    _save(batch/"metadata/ocr-plan-current.json",{"plan_id":plan_id,"file":archived.relative_to(batch).as_posix(),
        "sha256":file_sha256(archived),"records":len(plan),"statuses":dict(Counter(x["status"] for x in plan)),
        "scope":"Current native cache queues; no OCR call or automatic language approval"})
    return plan


def _checkpoint(batch, folder, plan):
    folder = _local(batch,folder.relative_to(batch).as_posix())
    path = folder/"checkpoint.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["config_fingerprint"]!=plan["config_fingerprint"] or data["result"]["status"]!="ocr_candidate_pending_review":
            return None
        for row in data["files"]:
            file = _local(batch,row["file"])
            if not file.is_file() or file_sha256(file)!=row["sha256"]:
                return None
        return {**data["result"],"checkpoint_reused":True,"engine_cli_calls_this_run":0,"engine_cache_hits_this_run":0}
    except (ValueError,KeyError,TypeError,OSError,json.JSONDecodeError):
        return None


def _operational_failure(meta):
    issues = meta.get("ocr_issues",[])
    return any(x.startswith("abbyy_cli_") or x=="abbyy_execution_or_export_failed" for x in issues)


def _execute(root, batch, record, folder, operation_events):
    import pdfplumber
    path = source_path(root,record["source_path"])
    if file_sha256(path)!=record["source_sha256"]:
        raise ValueError("Source changed after OCR plan")
    native = _local(batch,record["native_document_dir"])
    for name,sha in record["native_files"].items():
        if file_sha256(native/name)!=sha:
            raise ValueError("Native cache changed after OCR plan")
    folder.mkdir(parents=True,exist_ok=False)
    document = json.loads((native/"document.json").read_text(encoding="utf-8"))
    elements,tables,meta = [],[],{}
    error = None
    started = time.perf_counter()
    events = []
    engine_attempted = False
    try:
        with record_run(folder) as events:
            try:
                with pdfplumber.open(path) as pdf:
                    number = record["page_number"]
                    if number<1 or number>len(pdf.pages):
                        raise ValueError("OCR physical page outside source")
                    page = pdf.pages[number-1]
                    if record["reason"]=="short_or_empty_native_text" and not page.images:
                        meta = {"status":"skipped","ocr_issues":["actual_source_page_has_no_raster"],"ocr_status":"not_run"}
                    else:
                        with cache_policy(batch/"artifacts/ocr-cache",True):
                            engine_attempted = True
                            elements,meta,tables = extractors.ocr_pdf_page(path,page,document,record["profile"],folder)
            except Exception as exception:
                error = {"type":type(exception).__name__,"message":str(exception)}
                meta = {"status":"failed","ocr_status":"not_observed","ocr_issues":["local_OCR_execution_failed" if engine_attempted else "source_page_read_failed"]}
    finally:
        operation_events.extend(events)
    for item in [*elements,*tables]:
        item.update(review_status="pending",facts_approved=False,eligible_for_import=False,
                    representation_role="OCR_candidate_alternative",derived_from_queue_id=record["queue_id"])
    for table in tables:
        table.update(subject_scope_review_status="pending",document_scope_inheritance_allowed=False)
    write_jsonl(folder/"elements.jsonl",elements)
    write_jsonl(folder/"tables.jsonl",tables)
    _save(folder/"observation.json",meta)
    operational = _operational_failure(meta) or (error is not None and engine_attempted)
    status = "ocr_execution_failed" if operational else "blocked_execution_integrity" if error else "skip_no_raster_or_vector_page" if meta.get("status")=="skipped" else "ocr_candidate_pending_review" if elements or tables else "ocr_rejected" if meta.get("ocr_status")=="rejected" else "ocr_no_candidate"
    raw_observation = None
    raw_directory = None
    try:
        if meta.get("ocr_observation"):
            observation = (folder.parent/meta["ocr_observation"]).resolve()
            if not observation.is_relative_to(folder) or not observation.is_file():
                raise ValueError("OCR observation did not remain in owned attempt directory")
            raw_observation = {"file":observation.relative_to(batch).as_posix(),"sha256":file_sha256(observation)}
            observed = json.loads(observation.read_text(encoding="utf-8"))
            if observed.get("engine")!="abbyy.finereader.desktop_cli":
                raise ValueError("K3 supplement used an unrequested OCR engine")
            reference = observed.get("raw_artifact_ref",{})
            if reference.get("directory"):
                raw_directory = Path(reference["directory"]).resolve()
                if not raw_directory.is_relative_to(batch/"artifacts/ocr-cache"):
                    raise ValueError("OCR raw cache is outside this batch")
                for name,digest in reference.get("files",{}).items():
                    raw_file = _local(batch,(raw_directory.relative_to(batch)/name).as_posix())
                    if not raw_file.is_file() or file_sha256(raw_file)!=digest:
                        raise ValueError("OCR raw artifact changed before checkpoint")
            if observed.get("status")=="recognized" and (raw_directory is None or not all((raw_directory/name).is_file() for name in ["input.png","result.pdf","normalized.json"])):
                raise ValueError("Recognized ABBYY result lacks original image/PDF/normalized artifacts")
        elif meta.get("ocr_status")=="recognized":
            raise ValueError("Recognized OCR has no raw observation")
    except (ValueError,OSError,KeyError,TypeError) as exception:
        # Preserve real telemetry counts even when a post-execution artifact fails.
        status = "blocked_execution_integrity"
        raw_directory = None
        operational = False
        error = {"type":"ArtifactIntegrityError","message":str(exception)}
    result = {"queue_id":record["queue_id"],"document_id":record["document_id"],"document_version":record["document_version"],
              "source_path":record["source_path"],"source_sha256":record["source_sha256"],"page_number":record["page_number"],
              "reason":record["reason"],"status":status,"language":record["language"],"language_evidence":record["language_evidence"],
              "skip_reason":"actual_source_page_has_no_raster" if meta.get("status")=="skipped" else None,
              "config_fingerprint":record["config_fingerprint"],"error":error,"operational_failure":operational,
              "elements":len(elements),"tables":len(tables),"observation_ref":raw_observation,
              "operation_dir":folder.relative_to(batch).as_posix(),"wall_seconds":round(time.perf_counter()-started,6),
              "engine_cli_calls_this_run":sum(x["stage"]=="ocr.abbyy_cli" for x in events),
              "engine_cache_hits_this_run":sum(x["stage"]=="ocr.cache_lookup" and x.get("cache_hit") is True for x in events),
              "checkpoint_reused":False,"review_status":"pending","facts_approved":False,"eligible_for_import":False}
    _save(folder/"result.json",result)
    files = list(folder.rglob("*"))
    if raw_directory is not None:
        files += list(raw_directory.rglob("*"))
    manifest = []
    for p in sorted(set(files)):
        if p.is_file():
            p = _local(batch,p.relative_to(batch).as_posix())
            manifest.append({"file":p.relative_to(batch).as_posix(),"sha256":file_sha256(p)})
    _save(folder.parent/"checkpoint.json",{"config_fingerprint":record["config_fingerprint"],"result":result,"files":manifest})
    return result


def run_ocr_plan(root, batch, limit=None):
    """Run eligible pages serially; explicit limit counts new attempts, not checkpoint reuses."""
    started = time.perf_counter()
    if limit is not None and (type(limit) is not int or limit<1):
        raise ValueError("OCR limit must be a positive integer or None")
    root,batch = _batch(root,batch)
    plan = prepare_ocr_plan(root,batch)
    keys = [hashlib.sha256(x["queue_id"].encode()).hexdigest()[:16] for x in plan]
    if len(keys)!=len(set(keys)):
        raise ValueError("Short OCR work-directory identity collision")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    reports = batch/"reports/ocr-runs"/run_id
    reports.mkdir(parents=True,exist_ok=False)
    lock = batch/"metadata/.k3-ocr-run.lock"
    records,attempts,consecutive,stopped = [],0,0,False
    try:
        handle = lock.open("x",encoding="utf-8")
    except FileExistsError as error:
        raise ValueError("Another OCR runner or unreconciled execution lock exists") from error
    try:
        with handle:
            handle.write(run_id)
        for item in plan:
            base = {"queue_id":item["queue_id"],"document_id":item["document_id"],"source_sha256":item["source_sha256"],
                    "status":item["status"],"skip_reason":item["skip_reason"],"observation_ref":None,
                    "engine_cli_calls_this_run":0,"engine_cache_hits_this_run":0,"checkpoint_reused":False,
                    "facts_approved":False,"eligible_for_import":False}
            if item["status"]!="ready":
                records.append(base)
                continue
            folder = batch/"prepared/ocr-supplements"/hashlib.sha256(item["queue_id"].encode()).hexdigest()[:16]
            reused = _checkpoint(batch,folder,item)
            if reused is not None:
                records.append(reused)
                continue
            if stopped or (limit is not None and attempts>=limit):
                records.append({**base,"status":"not_run_engine_failure_stop" if stopped else "not_run_limit", 
                                "skip_reason":"three_consecutive_operational_engine_failures" if stopped else "explicit_attempt_limit"})
                continue
            attempts += 1
            operation = folder/("a-"+run_id)
            operation_events = []
            try:
                result = _execute(root,batch,item,operation,operation_events)
            except (ValueError,OSError,KeyError) as error:
                result = {**base,"status":"blocked_execution_integrity","skip_reason":str(error),"operational_failure":False,
                          "operation_dir":operation.relative_to(batch).as_posix(),
                          "engine_cli_calls_this_run":sum(x["stage"]=="ocr.abbyy_cli" for x in operation_events),
                          "engine_cache_hits_this_run":sum(x["stage"]=="ocr.cache_lookup" and x.get("cache_hit") is True for x in operation_events)}
            records.append(result)
            consecutive = consecutive+1 if result.get("operational_failure") else 0
            if consecutive>=3:
                stopped = True
    finally:
        lock.unlink(missing_ok=True)
    summary = {"run_id":run_id,"queue_items":len(plan),"new_attempts":attempts,
               "statuses":dict(Counter(x["status"] for x in records)),"checkpoint_reuses":sum(x["checkpoint_reused"] for x in records),
               "actual_engine_cli_calls":sum(x["engine_cli_calls_this_run"] for x in records),
               "actual_engine_cache_hits":sum(x["engine_cache_hits_this_run"] for x in records),
               "engine_failure_stop":stopped,"facts_approved":False,"database_connected":False,"network_calls":0,
               "wall_seconds":round(time.perf_counter()-started,6),
               "scope":"Local ABBYY OCR candidates only; no automatic language/content/compatibility approval"}
    write_jsonl(reports/"results.jsonl",records)
    _save(reports/"summary.json",summary)
    write_jsonl(batch/"reports/ocr-results.jsonl",records)
    _save(batch/"reports/ocr-summary.json",summary)
    return summary
