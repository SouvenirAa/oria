"""One-shot streaming integration of verified OCR candidates into flat K3 records."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import time

from .contracts import SourceRegion, canonical_json, file_sha256, identity, language_of, source_path, text_sha256
from .k3_ocr import _batch, _local


def _rows(path):
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def _save(path,value):
    path.write_text(canonical_json(value)+"\n",encoding="utf-8")


def _regions(value,sha):
    """Validate every nested source region, including table cells/notes."""
    if isinstance(value,list):
        for item in value:
            _regions(item,sha)
    elif isinstance(value,dict):
        if "coordinate_space" in value and "source_sha256" in value:
            region=SourceRegion.model_validate(value)
            if region.source_sha256!=sha:
                raise ValueError("OCR candidate region refers to a different source")
        else:
            for key,child in value.items():
                if key not in {"original_value","original_rows"}:
                    _regions(child,sha)


def _candidate_records(root,batch,result,document):
    operation=_local(batch,result["operation_dir"])
    if not operation.is_relative_to(batch/"prepared/ocr-supplements"):
        raise ValueError("OCR candidate operation is outside supplements")
    source=source_path(root,result["source_path"])
    if file_sha256(source)!=result["source_sha256"]:
        raise ValueError("OCR source has changed before merge")
    checkpoint=json.loads((operation.parent/"checkpoint.json").read_text(encoding="utf-8"))
    if checkpoint["config_fingerprint"]!=result["config_fingerprint"] or checkpoint["result"]["operation_dir"]!=result["operation_dir"]:
        raise ValueError("OCR candidate checkpoint differs from current result")
    for key in ["queue_id","document_id","document_version","source_sha256","page_number","status","elements","tables"]:
        if checkpoint["result"][key]!=result[key]:
            raise ValueError("OCR checkpoint/result identity or count differs")
    files={x["file"]:x["sha256"] for x in checkpoint["files"]}
    for name,sha in files.items():
        path=_local(batch,name)
        if not path.is_file() or file_sha256(path)!=sha:
            raise ValueError("OCR supplement checkpoint artifact changed")
    for name in ["elements.jsonl","tables.jsonl","observation.json","result.json"]:
        if (operation/name).relative_to(batch).as_posix() not in files:
            raise ValueError("OCR checkpoint does not seal required candidate records")
    ref=result.get("observation_ref")
    if not ref or ref["file"] not in files or files[ref["file"]]!=ref["sha256"]:
        raise ValueError("OCR candidate lacks sealed original observation")
    raw=json.loads(_local(batch,ref["file"]).read_text(encoding="utf-8"))
    if raw.get("engine")!="abbyy.finereader.desktop_cli" or raw.get("status")!="recognized":
        raise ValueError("Unrequested engine or nonrecognized original OCR in candidate merge")
    output={}
    for kind in ["elements","tables"]:
        output[kind]=[]
        for original in _rows(operation/(kind+".jsonl")):
            record=dict(original)
            for key in ["document_id","document_version","source_sha256"]:
                if record.get(key,document[key])!=document[key]:
                    raise ValueError("OCR candidate document identity differs")
                record[key]=document[key]
            if not record.get("source_regions"):
                raise ValueError("OCR candidate has no original source locator")
            _regions(record,document["source_sha256"])
            if any(r.get("page_number")!=result["page_number"] for r in record["source_regions"]):
                raise ValueError("OCR candidate physical page differs from observation")
            record.update(review_status="pending",facts_approved=False,eligible_for_import=False,
                          representation_role="OCR_candidate_alternative",derived_from_queue_id=result["queue_id"],
                          ocr_observation_ref=ref,ocr_config_fingerprint=result["config_fingerprint"])
            if kind=="tables":
                record.update(subject_scope_review_status="pending",document_scope_inheritance_allowed=False)
            output[kind].append(record)
    if len(output["elements"])!=result["elements"] or len(output["tables"])!=result["tables"]:
        raise ValueError("OCR candidate record counts differ from result")
    return output


def merge_ocr_supplements(root,batch,prepared):
    """Merge once; a marker explicitly rejects repeats or interrupted partial commits.

    Existing flat pages/documents/native caches remain unchanged. The returned
    summary is an increment for the caller's overall summary, not a quality pass.
    """
    started=time.perf_counter()
    root,batch=_batch(root,batch)
    prepared=Path(prepared)
    prepared=_local(batch,prepared.relative_to(batch).as_posix() if prepared.is_absolute() else prepared)
    if prepared==batch/"prepared/documents" or prepared.is_relative_to(batch/"prepared/ocr-supplements"):
        raise ValueError("OCR merge requires an independent flat prepared directory")
    required=["documents","pages","elements","tables","language-profiles","ocr-queue"]
    if not all((prepared/(name+".jsonl")).is_file() for name in required):
        raise ValueError("Final flat preparation is incomplete")
    original={name:file_sha256(prepared/(name+".jsonl")) for name in required}
    state=prepared/"ocr-merge-state.json"
    staging=prepared/"ocr-merge-staging"
    if state.exists() or staging.exists() or (prepared/"ocr-observations.jsonl").exists():
        raise ValueError("OCR merge already started/completed; use a fresh flat output, never append twice")
    results_path=_local(batch,"reports/ocr-results.jsonl")
    results_sha=file_sha256(results_path)
    results=list(_rows(results_path))
    documents={x["document_id"]:x for x in _rows(prepared/"documents.jsonl")}
    queues={x["queue_id"]:x for x in _rows(prepared/"ocr-queue.jsonl")}
    by_queue={x["queue_id"]:x for x in results}
    if len(by_queue)!=len(results) or set(by_queue)!=set(queues):
        raise ValueError("Every native queue must have exactly one current OCR result")
    candidates={"elements":[],"tables":[]};spans=defaultdict(list);observations=[]
    for result in results:
        queue=queues[result["queue_id"]]
        doc=documents.get(result["document_id"])
        if doc is None or queue["document_id"]!=doc["document_id"] or queue["source_sha256"]!=doc["source_sha256"] or result["source_sha256"]!=doc["source_sha256"]:
            raise ValueError("OCR result/queue/document identity differs")
        if result.get("document_version",doc["document_version"])!=doc["document_version"]:
            raise ValueError("OCR source version differs from flat document")
        observation={**result,"document_version":doc["document_version"],"source_regions":queue["source_regions"],
                     "review_status":"pending","facts_approved":False,"eligible_for_import":False}
        if result.get("operation_dir"):
            operation=_local(batch,result["operation_dir"])
            if not operation.is_relative_to(batch/"prepared/ocr-supplements"):
                raise ValueError("OCR operation must stay inside supplements")
            meta=operation/"observation.json"
            if meta.is_file():
                observation["supplement_observation"]={"file":meta.relative_to(batch).as_posix(),"sha256":file_sha256(meta),"content":json.loads(meta.read_text(encoding="utf-8"))}
        observations.append(observation)
        if result["status"]!="ocr_candidate_pending_review":
            continue
        if any(r.get("page_number")!=result["page_number"] for r in queue["source_regions"]):
            raise ValueError("OCR result physical page differs from native queue")
        additions=_candidate_records(root,batch,result,doc)
        for kind,records in additions.items():
            candidates[kind].extend(records)
            key="element_id" if kind=="elements" else "table_id"
            for record in records:
                text=record.get("text","") if kind=="elements" else " ".join(str(c.get("text","")) for c in record.get("cells",[]))
                spans[doc["document_id"]].append({"span_id":identity("language-span",doc["document_id"],"OCR",record[key],result["config_fingerprint"]),
                    "span_kind":"ocr_element" if kind=="elements" else "ocr_table",key:record[key],
                    "language_detected":language_of(text),"ocr_language_configured":result.get("language"),
                    "source_regions":record["source_regions"],"text_sha256":text_sha256(text),
                    "derived_from_queue_id":result["queue_id"],"review_status":"pending",
                    "representation_role":"OCR_candidate_alternative","language_configuration_is_not_content_approval":True})
    staging.mkdir()
    replacements=["elements","tables","language-profiles","ocr-queue","ocr-observations"]
    counts={}
    for kind in ["elements","tables"]:
        key="element_id" if kind=="elements" else "table_id"
        ids=[x[key] for x in candidates[kind]]
        if len(ids)!=len(set(ids)):
            raise ValueError("Duplicate OCR candidate record identity")
        new_ids=set(ids);count=0
        with (staging/(kind+".jsonl")).open("w",encoding="utf-8") as stream:
            for record in _rows(prepared/(kind+".jsonl")):
                if record[key] in new_ids:
                    raise ValueError("OCR/native identity collision; do not replace native")
                stream.write(canonical_json(record)+"\n");count+=1
            for record in candidates[kind]:
                stream.write(canonical_json(record)+"\n");count+=1
        counts[kind]=count
    seen_profiles=set()
    with (staging/"language-profiles.jsonl").open("w",encoding="utf-8") as stream:
        for profile in _rows(prepared/"language-profiles.jsonl"):
            doc_id=profile["document_id"];seen_profiles.add(doc_id)
            additions=spans.get(doc_id,[])
            if additions:
                profile["language_spans"]=[*profile.get("language_spans",[]),*additions]
                profile["ocr_candidate_language_counts"]=dict(Counter(x["language_detected"] for x in additions))
                profile["review_status"]="pending"
            stream.write(canonical_json(profile)+"\n")
    if set(spans)-seen_profiles:
        raise ValueError("OCR candidate has no flat document language profile")
    with (staging/"ocr-queue.jsonl").open("w",encoding="utf-8") as stream:
        for queue in _rows(prepared/"ocr-queue.jsonl"):
            result=by_queue[queue["queue_id"]]
            queue.update(native_status=queue.get("status"),status=result["status"],skip_reason=result.get("skip_reason"),
                         observation_ref=result.get("observation_ref"),ocr_result_ref={"file":"reports/ocr-results.jsonl","sha256":results_sha},
                         review_status="pending",facts_approved=False,eligible_for_import=False)
            stream.write(canonical_json(queue)+"\n")
    with (staging/"ocr-observations.jsonl").open("w",encoding="utf-8") as stream:
        for observation in observations:
            stream.write(canonical_json(observation)+"\n")
    if any(file_sha256(prepared/(name+".jsonl"))!=sha for name,sha in original.items()) or file_sha256(results_path)!=results_sha:
        raise ValueError("Flat inputs changed during OCR merge")
    summary={"queue_items":len(results),"statuses":dict(Counter(x["status"] for x in results)),
             "added_elements":len(candidates["elements"]),"added_tables":len(candidates["tables"]),
             "added_language_spans":sum(len(x) for x in spans.values()),"added_physical_pages":0,
             "record_counts":{**counts,"ocr-observations":len(observations),"ocr-queue":len(queues)},
             "facts_approved":0,"quality_automatically_passed":False,"database_writes":0,
             "wall_seconds":round(time.perf_counter()-started,6)}
    _save(state,{"status":"committing_do_not_repeat","original_flat_files":original,"ocr_results_sha256":results_sha})
    for name in replacements:
        (staging/(name+".jsonl")).replace(prepared/(name+".jsonl"))
    staging.rmdir()
    _save(state,{"status":"completed_do_not_repeat","original_flat_files":original,"ocr_results_sha256":results_sha,
                 "merged_files":{name:file_sha256(prepared/(name+".jsonl")) for name in replacements},"summary":summary})
    return summary
