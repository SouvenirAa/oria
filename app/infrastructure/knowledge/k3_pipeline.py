"""K3 offline orchestration: immutable sources, parsed representations, exact identity candidates."""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import inspect
import json
from pathlib import Path
import time
import re
from uuid import UUID, uuid5
from urllib.parse import urljoin

from .contracts import canonical_json, file_sha256, identity, write_jsonl, source_path

VERSION = "oria.knowledge.k3.v1"
NAMESPACE = UUID("23c63777-7f0b-4e21-a439-1be353647c61")
FORMATS = {"pdf", "html", "json", "rendered_dom_json"}
IR_FILES = ("pages", "elements", "tables", "figures", "ocr_queue")


def rows(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def save(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")


def plan(root, audit, output):
    root, audit, output = map(lambda p:Path(p).resolve(),(root,audit,output))
    if not output.is_relative_to(root/"data/knowledge/batches") or (output.exists() and any(output.iterdir())):
        raise ValueError("Plan output must be a new knowledge batch directory")
    records = list(rows(audit/"document-observation-audit.jsonl"))
    by_id = {r["record_id"]:r for r in records}
    if len(by_id)!=len(records):
        raise ValueError("Audit source record identities are not unique")
    groups = list(rows(audit/"document-units.jsonl"))
    inspections = {r["sha256"]:r for r in rows(audit/"unique-file-inspections.jsonl")}
    best = {g["best_record_id"] for g in groups if not g["best_representation_status"].startswith("isolated")}
    unit_for_record = defaultdict(list)
    for group in groups:
        for key in set([*group["catalog_record_ids"],group["best_record_id"]]):
            unit_for_record[key].append(group["unit_key"])
    chosen = [r for r in records if not r["quarantined"] and not r["audit_status"].startswith("isolated")
              and (r["kind"] in {"documents","official-generated-exports"} or r["record_id"] in best)]
    catalog_cache = {}
    source_contexts = {}
    for record in chosen:
        catalog = record["catalog"]
        if catalog not in catalog_cache:
            catalog_cache[catalog] = list(rows(root/catalog))
        original = catalog_cache[catalog][record["line_number"]-1]
        source_contexts[record["record_id"]] = {"record_id":record["record_id"],"catalog":catalog,
            "line_number":record["line_number"],"source_catalog_document_id":record.get("document_id"),
            "source_urls":record["source_urls"],"categories":record["categories"],
            "manufacturers":record["manufacturers"],"representation":record.get("representation"),
            "audit_status":record["audit_status"],"audit_issues":record["issues"],
            "unit_keys":unit_for_record[record["record_id"]],"original_metadata":original}
    sources = defaultdict(lambda:{"paths":set(),"contexts":[]})
    excluded = []
    for record in chosen:
        for item in record["observations"]:
            sha = item["sha256"]
            if item["format"] not in FORMATS or item["status"] in {
                "metadata_empty_or_unclassified_json","blocked_or_error_body","navigation_or_dynamic_shell","parse_or_decode_failed"}:
                excluded.append({"record_id":record["record_id"],"source_sha256":sha,"reason":item["status"],"format":item["format"]})
                continue
            selected = sources[sha]
            selected["format"] = item["format"]
            selected["paths"].update(f["path"] for f in record["files"] if f["expected_sha256"]==sha)
            if record["record_id"] not in selected["contexts"]:
                selected["contexts"].append(record["record_id"])
    tasks = []
    for sha, item in sorted(sources.items()):
        paths = sorted(item["paths"])
        if not paths:
            raise ValueError("Missing selected source path")
        source = (root/paths[0]).resolve()
        if not source.is_relative_to(root/"data/knowledge") or file_sha256(source)!=sha:
            raise ValueError("Selected source path/SHA mismatch")
        contexts = [source_contexts[key] for key in sorted(item["contexts"])]
        urls = sorted({url for c in contexts for url in c["source_urls"]})
        titles = [c["original_metadata"].get("title") for c in contexts if c["original_metadata"].get("title")]
        tasks.append({"task_id":identity("k3-source",sha,item["format"]),
            "document_id":str(uuid5(NAMESPACE,"document:"+item["format"]+":"+sha)),
            "document_version":"sha256:"+sha,"source_path":paths[0],"source_paths":paths,
            "source_sha256":sha,"format":item["format"],"source_url":urls[0] if urls else None,
            "source_urls":urls,"title":titles[0] if titles else source.name,
            "contexts":contexts,"audit_inspection":inspections[sha],
            "profile":{},"pipeline_version":VERSION})
    output.mkdir(parents=True,exist_ok=True)
    write_jsonl(output/"parse-tasks.jsonl",tasks)
    write_jsonl(output/"audit-groups.jsonl",groups)
    write_jsonl(output/"source-observation-ledger.jsonl",records)
    write_jsonl(output/"excluded-representations.jsonl",excluded)
    write_jsonl(output/"source-contexts.jsonl",list(source_contexts.values()))
    summary={"audit_groups":len(groups),"source_observations":len(records),"parse_tasks":len(tasks),
        "formats":dict(Counter(t["format"] for t in tasks)),"audit_statuses":dict(Counter(g["best_representation_status"] for g in groups)),
        "sha_dedup_only":True,"historical_versions_retained":True,"network_calls":0,"database_written":False}
    save(output/"plan-summary.json",summary)
    return summary


def _parse_worker(root, task, output, parser_fingerprint):
    from .k3_parsing import parse_document
    if not re.fullmatch(r"[0-9a-f]{64}",task["source_sha256"]):
        raise ValueError("Invalid task source identity")
    if file_sha256(source_path(Path(root),task["source_path"]))!=task["source_sha256"]:
        raise ValueError("Source changed before checkpoint reuse")
    folder = Path(output)/task["source_sha256"]
    checkpoint = folder/"checkpoint.json"
    config = identity("k3-config",task,parser_fingerprint)
    if checkpoint.exists():
        old=json.loads(checkpoint.read_text(encoding="utf-8"))
        if old["config_fingerprint"]!=config:
            raise ValueError("Existing document checkpoint belongs to different input/parser")
        for entry in old["files"]:
            if file_sha256(folder/entry["file"])!=entry["sha256"]:
                raise ValueError("Prepared checkpoint content changed")
        return {**old["result"],"cache_hit":True}
    if folder.exists() and any(folder.iterdir()):
        raise ValueError("Incomplete existing document output; use fresh output")
    folder.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter()
    try:
        result=parse_document(Path(root),task,folder/"artifacts")
    except Exception as error:
        result={"document":{"document_id":task["document_id"],"document_version":task["document_version"],
                 "source_sha256":task["source_sha256"],"source_path":task["source_path"],"title":task["title"]},
                 "status":"parse_failed","issues":[type(error).__name__+": "+str(error)],"language_profile":{},"cleaned_text":""}
    result["document"].update(pipeline_version=VERSION,source_urls=task["source_urls"],
        source_paths=task["source_paths"],source_context_record_ids=[c["record_id"] for c in task["contexts"]],
        parse_status=result.get("status",result["document"].get("parse_status","partial")),
        issues=sorted(set(result.get("issues",[]))),facts_approved=False,eligible_for_import=False)
    for key in ("source_query_context","declared_counts","body_selection","total_source_pages","embedded_html"):
        if key in result:
            result["document"][key]=result[key]
    save(folder/"document.json",result["document"])
    save(folder/"language-profile.json",result.get("language_profile",{}))
    for key in IR_FILES:
        values=result.get(key,[])
        for row in values:
            row.setdefault("document_id",task["document_id"])
            row.setdefault("document_version",task["document_version"])
        write_jsonl(folder/(key+".jsonl"),values)
    (folder/"body-text.txt").write_text(result.get("cleaned_text", ""),encoding="utf-8")
    summary={"source_sha256":task["source_sha256"],"document_id":task["document_id"],
        "format":task["format"],"status":result["document"]["parse_status"],
        "counts":{key:len(result.get(key,[])) for key in IR_FILES},"issues":result.get("issues",[])}
    save(folder/"timing.json",{"wall_seconds":round(time.perf_counter()-started,6),"cache_hit":False})
    files=[{"file":p.name,"sha256":file_sha256(p)} for p in sorted(folder.iterdir()) if p.is_file() and p.name not in {"checkpoint.json","timing.json"}]
    save(checkpoint,{"config_fingerprint":config,"files":files,"result":summary})
    return {**summary,"cache_hit":False}


def parse_all(root, tasks_path, output, workers=2):
    root,output=Path(root).resolve(),Path(output).resolve()
    if not output.is_relative_to(root/"data/knowledge/batches"):
        raise ValueError("Prepared output must stay in knowledge batches")
    tasks=list(rows(tasks_path))
    code=[root/"app/infrastructure/knowledge"/f for f in ["k3_parsing.py","extractors.py","contracts.py"]]
    fingerprint={str(p.relative_to(root)):file_sha256(p) for p in code}
    fingerprint["checkpoint_worker_sha256"]=hashlib.sha256(inspect.getsource(_parse_worker).encode("utf-8")).hexdigest()
    output.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter();completed=[]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(_parse_worker,str(root),task,str(output),fingerprint):task for task in tasks}
        for future in as_completed(futures):
            record=future.result();completed.append(record)
            if len(completed)%20==0 or len(completed)==len(tasks):
                print(json.dumps({"parsed":len(completed),"total":len(tasks),"statuses":dict(Counter(r["status"] for r in completed))}),flush=True)
    completed.sort(key=lambda r:r["source_sha256"])
    write_jsonl(output.parent/"parse-results.jsonl",completed)
    summary={"documents":len(completed),"statuses":dict(Counter(r["status"] for r in completed)),
        "counts":{key:sum(r["counts"][key] for r in completed) for key in IR_FILES},
        "cache_hits":sum(r["cache_hit"] for r in completed),"wall_seconds":round(time.perf_counter()-started,3),
        "database_written":False,"embedding_calls":0,"new_OCR_calls":0,"new_network_calls":0}
    save(output.parent/"parse-summary.json",summary)
    return summary


def _subject_input(document, task, body):
    """Actual explicit titles can identify a subject; cover lines/capture labels stay candidates."""
    result={**document,"body_text":body,"categories":sorted({c for x in task["contexts"] for c in x["categories"]})}
    if document["parse_status"] in {"no_body","parse_failed"}:
        return {**result,"title":"","subject_evidence":[],"body_text":""}
    roles={"document_title":"document_title","primary_heading":"main_heading",
           "declared_document_subject_candidate":"declared_subject_scope"}
    evidence=[]
    for item in document.get("subject_evidence",[]):
        role=item.get("role")
        # Even a JSON root title must be captured source content; URL/catalog hints are never passed here.
        direct=role in roles
        evidence.append({**item,"basis":roles.get(role,"cover_candidate" if role=="cover_text_candidate" else "captured_context_candidate"),
                         "verified_subject":direct,"identity_evidence_method":"literal_source_title_or_named_root_field" if direct else "scope_review_pending"})
    result["subject_evidence"]=evidence
    categories=result["categories"]
    if any(c.startswith("board_") or c in {"cpu_support","memory_qvl","memory_qvl_data","bios_history","bios_release_notes","motherboard_manual"} for c in categories):
        result["category"]="Motherboard"
    elif any(c.startswith("psu_") or c in {"power_supply","modular_cable_compatibility"} for c in categories):
        result["category"]="PSU"
    # Only literal factory text in the actual title/subject corroborates the source organization.
    raw_brands=sorted({m for c in task["contexts"] for m in c["manufacturers"] if m and m!="unknown"})
    subjects=" ".join(x.get("text","") for x in evidence)
    brands=[b for b in raw_brands if re.search(r"(?<!\w)"+re.escape(b)+r"(?!\w)",subjects,re.I)]
    if len(brands)==1:
        result["manufacturer_name"]=brands[0]
        result["manufacturer_verified"]=True
    return result


def repair_transports(root, batch):
    """Explicit, checksummed overlays for transport-encoded source bytes."""
    from .k3_transport import repair_gzip_source
    root,batch=Path(root).resolve(),Path(batch).resolve()
    if not batch.is_relative_to(root/"data/knowledge/batches"):
        raise ValueError("Repair output must remain in knowledge batches")
    manifest=batch/"metadata/transport-overlays.json"
    if manifest.exists():
        raise ValueError("Transport overlay manifest already exists; reuse the validated overlay")
    overlays=[]
    for task in rows(batch/"metadata/plan/parse-tasks.jsonl"):
        source=source_path(root,task["source_path"])
        with source.open("rb") as stream:magic=stream.read(2)
        if magic!=b"\x1f\x8b":continue
        folder=batch/"prepared/t"/task["source_sha256"][:16]
        result=repair_gzip_source(root,task,folder/"a")
        doc=result["document"]
        doc.update(pipeline_version=VERSION,source_urls=task["source_urls"],source_paths=task["source_paths"],
            source_context_record_ids=[c["record_id"] for c in task["contexts"]],parse_status=result["status"],
            issues=sorted(set(result.get("issues",[]))),facts_approved=False,eligible_for_import=False,
            transport_repair=result["transport_repair"])
        for key in ("source_query_context","declared_counts","body_selection","total_source_pages","embedded_html"):
            if key in result:doc[key]=result[key]
        save(folder/"document.json",doc)
        save(folder/"language-profile.json",result.get("language_profile",{}))
        for key in IR_FILES:
            for row in result.get(key,[]):
                row.setdefault("document_id",task["document_id"])
                row.setdefault("document_version",task["document_version"])
            write_jsonl(folder/(key+".jsonl"),result.get(key,[]))
        (folder/"body-text.txt").write_text(result.get("cleaned_text",""),encoding="utf-8")
        save(folder/"timing.json",{"wall_seconds":result["elapsed_seconds"]})
        overlays.append({"source_sha256":task["source_sha256"],"source_path":task["source_path"],
            "folder":folder.relative_to(root).as_posix(),"status":result["status"],
            "files":[{"path":p.relative_to(root).as_posix(),"sha256":file_sha256(p)} for p in sorted(folder.rglob("*")) if p.is_file()]})
    save(manifest,{"overlays":overlays,"raw_sources_modified":False,"native_checkpoints_modified":False})
    return {"transport_overlays":len(overlays),"statuses":dict(Counter(x["status"] for x in overlays))}


def assemble(root, batch, catalog_dir, output=None):
    from .k3_identity import assemble_catalog, match_document
    root,batch,catalog_dir=map(lambda p:Path(p).resolve(),(root,batch,catalog_dir))
    output=Path(output).resolve() if output else batch/"prepared"
    if not output.is_relative_to(root/"data/knowledge/batches"):
        raise ValueError("Final preparation must remain in knowledge batches")
    targets=["documents","pages","elements","tables","figures","applicability","group-statuses",
             "source-relationships","language-profiles","ocr-queue","issues","catalog-products",
             "catalog-aliases","alias-conflicts","alias-sources"]
    if any((output/(name+".jsonl")).exists() for name in targets):
        raise ValueError("Final prepared records already exist; use a fresh output directory")
    products=list(rows(catalog_dir/"catalog-products.jsonl"))
    sources=list(rows(catalog_dir/"alias-sources.jsonl"))
    catalog=assemble_catalog(products,sources)
    # Exported vocabulary and reconstructed lookup must describe the same exact dictionary.
    if list(rows(catalog_dir/"catalog-aliases.jsonl"))!=catalog["aliases"] or list(rows(catalog_dir/"alias-conflicts.jsonl"))!=catalog["conflicts"]:
        raise ValueError("Frozen catalog dictionary differs from matcher reconstruction")
    tasks=list(rows(batch/"metadata/plan/parse-tasks.jsonl"))
    groups=list(rows(batch/"metadata/plan/audit-groups.jsonl"))
    overlays={}
    overlay_manifest=batch/"metadata/transport-overlays.json"
    if overlay_manifest.exists():
        for overlay in json.loads(overlay_manifest.read_text(encoding="utf-8"))["overlays"]:
            if file_sha256(source_path(root,overlay["source_path"]))!=overlay["source_sha256"]:
                raise ValueError("Transport source changed")
            for artifact in overlay["files"]:
                if file_sha256(source_path(root,artifact["path"]))!=artifact["sha256"]:
                    raise ValueError("Transport overlay changed")
            overlays[overlay["source_sha256"]]=source_path(root,overlay["folder"])
    prior_language_path=root/"data/knowledge/reports/language-audit-20261024/language-classification.jsonl"
    prior_language_sha=file_sha256(prior_language_path)
    prior_languages=defaultdict(list)
    for review in rows(prior_language_path):
        if review.get("needs_review") or not review.get("eligible_for_language_statistics"):
            continue
        for artifact in review.get("source_artifacts",[]):
            prior_languages[artifact["sha256"]].append({"review_file":prior_language_path.relative_to(root).as_posix(),
                "review_file_sha256":prior_language_sha,"unit_id":review["unit_id"],"languages_present":review.get("languages_present",[]),
                "category":review.get("category"),"review_scope":"same_source_bytes_document_body; not blanket per-element approval"})
    resource_index=defaultdict(list)
    for resource in rows(root/"data/knowledge/batches/k1-closure-and-corpus-audit-20261025/reports/corpus-audit-r5/resource-links.jsonl"):
        resource_index[(resource["parent_sha256"],resource["image_url"])].extend(resource["archived_paths"])
    asset_hashes={}
    counts=Counter();statuses=Counter();matches=Counter();language=Counter();group_docs=defaultdict(set)
    documents={};started=time.perf_counter()
    output.mkdir(parents=True,exist_ok=True)
    streams={name:(output/(name+".jsonl")).open("w",encoding="utf-8") for name in targets}
    def emit(name,value):
        streams[name].write(canonical_json(value)+"\n");counts[name]+=1
    try:
        for task in tasks:
            folder=overlays.get(task["source_sha256"],batch/"prepared/documents"/task["source_sha256"])
            doc=json.loads((folder/"document.json").read_text(encoding="utf-8"))
            if task["format"]=="rendered_dom_json" or doc.get("embedded_html"):
                context=doc.get("source_query_context") or {}
                captured=next(((key,context[key]) for key in ["url","request_url","captured_url"]
                               if isinstance(context.get(key),str) and context[key].startswith(("https://","http://"))),None)
                if captured:
                    key,url=captured
                    doc["catalog_source_urls"]=task["source_urls"]
                    doc["captured_source_url"]={"value":url,"source_regions":[{"source_sha256":task["source_sha256"],
                        "coordinate_space":"json_pointer","json_pointer":"/"+key}]}
                    doc["source_url"]=url
                    doc["source_urls"]=sorted(set([*task["source_urls"],url]))
                    if url not in task["source_urls"]:
                        doc["issues"]=sorted(set([*doc["issues"],"captured_URL_context_differs_from_catalog_source_alias"]))
                        doc["source_url_resolution"]="captured_source_context_with_original_catalog_aliases_preserved"
            figures=list(rows(folder/"figures.jsonl"))
            unresolved=0
            for figure in figures:
                asset_url=figure.get("asset_source_url")
                if asset_url:
                    absolute=urljoin(doc.get("source_url") or "",asset_url)
                    paths=sorted(set(resource_index.get((task["source_sha256"],absolute),[])))
                    checked=[]
                    for key in paths:
                        path=source_path(root,key)
                        if path.is_file():
                            if key not in asset_hashes:asset_hashes[key]=file_sha256(path)
                            checked.append({"source_path":key,"sha256":asset_hashes[key]})
                    figure.update(resolved_asset_url=absolute,archived_assets=checked,
                                  asset_status="archived_semantics_pending" if checked else "inline_source_unparsed" if asset_url.startswith("data:") else "not_archived")
                    if figure["asset_status"]=="not_archived":unresolved+=1
                else:
                    figure.update(asset_status="region_in_original_source",asset_source_path=task["source_path"],
                                  asset_source_sha256=task["source_sha256"])
            if unresolved:
                doc["issues"]=sorted(set([*doc["issues"],"linked_body_assets_not_archived"]))
            doc["asset_resolution"]={"figures":len(figures),"unresolved_external_assets":unresolved,
                                     "image_semantics_automatically_approved":False}
            documents[doc["document_id"]]=doc
            body=(folder/"body-text.txt").read_text(encoding="utf-8")
            scope=match_document(_subject_input(doc,task,body),catalog)
            scope.update(source_sha256=task["source_sha256"],compatibility_facts_approved=False)
            doc.update(identity_status=scope["status"],dictionary_version=catalog["dictionary_version"],
                content_review_status="pending",publication_status="not_prepared_for_publication")
            emit("documents",doc);emit("applicability",scope)
            statuses[doc["parse_status"]]+=1;matches[scope["status"]]+=1
            lang=json.loads((folder/"language-profile.json").read_text(encoding="utf-8"))
            lang["prior_same_SHA_document_body_reviews"]=prior_languages.get(task["source_sha256"],[])
            lang.setdefault("document_id",doc["document_id"]);emit("language-profiles",lang)
            language[lang.get("primary_language","und")]+=1
            for key in IR_FILES:
                for row in figures if key=="figures" else rows(folder/(key+".jsonl")):
                    emit("ocr-queue" if key=="ocr_queue" else key,row)
            for reason in doc["issues"]:
                emit("issues",{"document_id":doc["document_id"],"document_version":doc["document_version"],
                               "source_sha256":task["source_sha256"],"issue":reason,"status":"pending","approved":False})
            units=sorted({u for c in task["contexts"] for u in c["unit_keys"]})
            for unit in units:
                group_docs[unit].add(doc["document_id"])
                emit("source-relationships",{"unit_key":unit,"document_id":doc["document_id"],
                    "document_version":doc["document_version"],"source_sha256":task["source_sha256"],
                    "record_ids":sorted({c["record_id"] for c in task["contexts"] if unit in c["unit_keys"]}),
                    "relationship":"observed_representation_or_revision_of_audit_group",
                    "chronological_supersession_asserted":False,"approved":False})
        for group in groups:
            doc_ids=sorted(group_docs[group["unit_key"]]);states=[documents[x]["parse_status"] for x in doc_ids]
            if group["best_representation_status"].startswith("isolated"):
                state="isolated_from_knowledge"
            elif not states or all(s in {"no_body","parse_failed"} for s in states):
                state="isolated_no_parsed_body"
            elif all(s=="usable" for s in states) and not any(documents[x]["issues"] for x in doc_ids):
                state="parsed_candidate_for_K4_review"
            else:
                state="parsed_with_open_issues"
            emit("group-statuses",{"unit_key":group["unit_key"],"audit_status":group["best_representation_status"],
                "k3_status":state,"document_ids":doc_ids,"parse_statuses":dict(Counter(states)),
                "original_source_record_ids":group["catalog_record_ids"],"facts_approved":False,"eligible_for_import":False})
        for key,values in [("catalog-products",products),("catalog-aliases",catalog["aliases"]),
                           ("alias-conflicts",catalog["conflicts"]),("alias-sources",sources)]:
            for value in values:emit(key,value)
    finally:
        for stream in streams.values():stream.close()
    summary={"pipeline_version":VERSION,"audit_groups":len(groups),"parsed_representations":len(tasks),
        "record_counts":dict(counts),"parse_statuses":dict(statuses),"identity_statuses":dict(matches),
        "detected_languages_not_approved":dict(language),"dictionary_version":catalog["dictionary_version"],
        "catalog_products":len(products),"transport_repair_overlays":len(overlays),"wall_seconds":round(time.perf_counter()-started,3),
        "facts_approved":0,"database_writes":0,"embedding_calls":0,"chunks_generated":0,
        "scope":"K3 parsed source/identity candidates only, not K4 facts/chunks or K5 retrieval approval"}
    save(output/"summary.json",summary)
    return summary
