"""Offline K6 admission inventory. No database, network, model or approval writes."""
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[3]
BATCH = ROOT / "data/knowledge/batches/k6-import-rehearsal-20261029"
CORPUS = ROOT / "data/knowledge/batches/k5-offline-completion-20261029/prepared"
MAIN = ROOT / "data/knowledge/batches/k5-model-acceptance-20261029"
BGE = ROOT / "data/knowledge/batches/k5-candidate-bge-20261029"
FLAGS = ("eligible_for_import", "eligible_for_online", "eligible_for_rule_use", "facts_approved")


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1048576), b""): h.update(block)
    return h.hexdigest()


def text_sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_id(kind, key):
    return str(uuid5(NAMESPACE_URL, "oria:k6:" + kind + ":" + key))


def rows(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def write_rows(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        for row in records:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": sha(path), "count": len(records)}


def checked_source(source, cache):
    key = (source.get("source_path"), source.get("source_sha256"))
    if key not in cache:
        raw, expected = key
        p = (ROOT / raw).resolve() if isinstance(raw, str) else None
        if p is None: reason = "source_reference_missing"
        elif not p.is_relative_to(ROOT.resolve()): reason = "source_path_outside_workspace"
        elif not p.is_file(): reason = "source_missing"
        elif sha(p) != expected: reason = "source_sha_mismatch"
        else: reason = None
        cache[key] = reason
    return cache[key]


def chunk_problems(row, source_cache):
    problems = []
    if checked_source(row, source_cache): problems.append(checked_source(row, source_cache))
    if text_sha(row["content"]) != row["content_sha256"]: problems.append("content_sha_mismatch")
    if text_sha(row["embedding_text"]) != row["embedding_text_sha256"]: problems.append("embedding_sha_mismatch")
    if not row.get("source_regions"): problems.append("missing_locator")
    for region in row.get("source_regions", []):
        if region.get("source_sha256", row["source_sha256"]) != row["source_sha256"]: problems.append("locator_source_mismatch")
        if "page_number" in region and region.get("page_index") != region["page_number"] - 1:
            problems.append("page_number_index_mismatch")
    if row.get("eligible_for_explanation_test") is not True: problems.append("not_explanation_qualified")
    if any(row.get(flag) is True for flag in FLAGS): problems.append("unexpected_production_permission")
    return sorted(set(problems))


def prepare(batch=BATCH):
    prepared = batch / "prepared"
    source_cache, excluded = {}, []
    chunks = rows(CORPUS / "chunks.jsonl")
    by_chunk = {r["chunk_id"]: r for r in chunks}
    if len(by_chunk) != len(chunks): raise ValueError("duplicate_chunk_id")
    accepted, documents = [], {}
    for row in chunks:
        reasons = chunk_problems(row, source_cache)
        if reasons:
            excluded.append({"kind": "chunk", "key": row["chunk_id"], "reasons": reasons}); continue
        did = row["document_id"]
        identity = (row["document_version"], row["source_sha256"], row["source_path"])
        if did in documents and documents[did]["identity"] != identity: raise ValueError("document_version_conflict")
        documents.setdefault(did, {"id": did, "identity": identity, "evidence_id": stable_id("evidence", did + ":" + row["source_sha256"]),
            "source_path": row["source_path"], "source_sha256": row["source_sha256"], "source_url": row.get("source_url"),
            "version": row["document_version"], "source_scope": row.get("source_scope"), "state": "draft", "production_approved": False})
        accepted.append({**row, "id": stable_id("chunk", row["chunk_id"]), "legacy_chunk_id": row["chunk_id"],
            "rehearsal_only": True, "admission_status": "staging", "production_approved": False})
    product_path = batch / "metadata/catalog-baseline.jsonl"
    manufacturer_path = batch / "metadata/manufacturers-baseline.jsonl"
    products = {r["id"]: r for r in rows(product_path)} if product_path.exists() else {}
    manufacturers = {r["id"]: r for r in rows(manufacturer_path)} if manufacturer_path.exists() else {}
    aliases = []
    for row in rows(CORPUS / "approved-aliases.jsonl"):
        reasons = []
        source = row["source_metadata"]
        if checked_source(source, source_cache): reasons.append(checked_source(source, source_cache))
        if row["entity_layer"] == "product":
            target = products.get(row["product_id"])
            if target is None: reasons.append("product_target_not_in_baseline")
            elif target["category"] != row["scope_key"]: reasons.append("product_category_mismatch")
        if row["entity_layer"] == "manufacturer" and row["manufacturer_id"] not in manufacturers:
            reasons.append("manufacturer_target_not_in_baseline")
        if reasons: excluded.append({"kind": "alias", "key": row["id"], "reasons": sorted(set(reasons))}); continue
        aliases.append({**row, "rehearsal_only": True, "production_approved": False})
    translations = {r["query_id"]: r for r in rows(MAIN / "prepared/model-translations.jsonl")}
    translated = []
    for approval in rows(MAIN / "prepared/model-translation-semantic-approval.jsonl"):
        if not approval["pivot_approved_for_retrieval"]: continue
        row = translations[approval["query_id"]]
        if row["request_identity_sha256"] != approval["request_identity_sha256"] or row["result"]["pivot"] != approval["pivot"]:
            raise ValueError("translation_approval_identity_mismatch")
        translated.append({"id": stable_id("translation-cache", row["request_identity_sha256"]), "source": row,
            "approval": approval, "rehearsal_only": True, "production_approved": False,
            "full_semantic_equivalence_certified": approval["full_semantic_equivalence_certified"]})
    ranked = {r["query_id"]: r for r in rows(BGE / "evaluation/reranked-results.jsonl")}
    reranked, invocations = [], {}
    for qid, row in ranked.items():
        if row["rerank_degraded"]:
            excluded.append({"kind": "rerank", "key": qid, "reasons": ["latest_result_degraded"]}); continue
        key = row["trace"]["cache_key"];rawpath = BGE / "raw/api" / (key + ".json.gz")
        raw = json.load(gzip.open(rawpath, "rt", encoding="utf-8"));payload = raw["request"]["payload"]
        encoded = json.dumps(raw["request"], sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        if hashlib.sha256(encoded).hexdigest() != key: raise ValueError("rerank_cache_identity_changed")
        ids = row["candidate_ids"]
        if payload["documents"] != [by_chunk[c]["embedding_text"] for c in ids] or payload["query"] != row["query"]:
            raise ValueError("rerank_document_mapping_mismatch")
        result = raw["response"]["results"]
        if sorted(x["index"] for x in result) != list(range(len(ids))) or any(not math.isfinite(x["relevance_score"]) for x in result):
            raise ValueError("rerank_score_closure_invalid")
        invocation = raw["invocation"]; invocations[invocation["invocation_id"]] = invocation
        reranked.append({"id": stable_id("rerank-cache", key), "query_id": qid, "cache_key": key,
            "query_sha256": text_sha(row["query"]), "ordered_candidates": [{"id": stable_id("chunk", c), "legacy_chunk_id": c,
            "content_sha256": by_chunk[c]["embedding_text_sha256"]} for c in ids], "results": result,
            "source_invocation_id": invocation["invocation_id"], "invocation": invocation,
            "raw_response_uri": rawpath.relative_to(ROOT).as_posix(), "raw_response_sha256": sha(rawpath),
            "model_identity": {"url":raw["request"]["url"], "model":payload["model"]},
            "source_request_seconds": row["trace"]["seconds"], "publication_fingerprint": row["retrieval_generation_sha256"],
            "rehearsal_only":True, "production_approved":False})
    outputs = {}
    for name, records in (("documents", list(documents.values())), ("chunks", accepted), ("aliases", aliases),
                           ("translation-cache-candidates", translated), ("rerank-cache-candidates", reranked),
                           ("rerank-source-invocations", list(invocations.values())), ("excluded", excluded)):
        outputs[name] = write_rows(prepared / (name + ".jsonl"), records)
    report = {"prepared_outputs": outputs, "source_files_checked": len(source_cache),
        "source_file_problem_counts":dict(Counter(x for x in source_cache.values() if x)),
        "excluded_counts":dict(Counter(x["kind"] for x in excluded)), "production_approval_granted":False,
        "formal_import_eligible_rows":0, "alias_targets_verified_against_baseline":bool(products and manufacturers),
        "catalog_baseline_path":str(product_path.relative_to(ROOT)), "manufacturer_baseline_path":str(manufacturer_path.relative_to(ROOT)),
        "locator_scope":"presence/source hash/page arithmetic checked; semantic original readback inherited from K4/K5, not newly asserted for every region",
        "translation_scope":"approved K5 protected-pivot candidates, not full semantic equivalence or new document evidence",
        "no_database_or_model_calls":True}
    (batch / "metadata/admission-inventory.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return report


def table_projection(batch=BATCH):
    """Map verified inputs to stage-only SQL rows; no source approval is granted."""
    from datetime import datetime, timezone
    prepared = batch / "prepared"
    stamp_path = batch / "metadata/preparation-time.json"
    if not stamp_path.exists():
        stamp_path.write_text(json.dumps({"snapshot_verified_at":datetime.now(timezone.utc).isoformat()}),encoding="utf-8")
    stamp = json.loads(stamp_path.read_text())["snapshot_verified_at"]
    docs, chunks, aliases = (rows(prepared / (name+".jsonl")) for name in ("documents","chunks","aliases"))
    dictionary_id = stable_id("dictionary","k6-rehearsal-v1")
    catalog_sha = sha(batch / "metadata/catalog-baseline.jsonl")
    logical_sha = sha(prepared / "chunks.jsonl")
    aliases_sha = sha(prepared / "aliases.jsonl")
    ts = defaultdict(list)
    ts["dictionary_releases"] = [{"id":dictionary_id,"version":"k6-rehearsal-20261029-v1","status":"draft",
        "manifest_uri":(batch / "metadata/admission-inventory.json").relative_to(ROOT).as_posix(),
        "manifest_sha256":sha(batch / "metadata/admission-inventory.json"),"normalizer_version":"nfkc-casefold-whitespace-v1",
        "source_manifest_sha256":aliases_sha,"validation_report_uri":(batch / "metadata/admission-inventory.json").relative_to(ROOT).as_posix(),
        "metadata":{"rehearsal_only":True,"production_approved":False}}]
    groups = defaultdict(list)
    for c in chunks: groups[c["document_id"]].append(c)
    for d in docs:
        group = groups[d["id"]];first=group[0];scope=d["source_scope"] or {}
        if not isinstance(scope, dict): scope={"source_scope_text":scope}
        title=scope.get("source_title") or scope.get("source_model") or Path(d["source_path"]).name
        languages=sorted({c["language_annotations"]["source_language"]["language_tag"] for c in group})
        primary=languages[0] if len(languages)==1 else "mul"
        ts["evidence_records"].append({"id":d["evidence_id"],"visibility":"public","user_id":None,"source_kind":"manufacturer",
            "source_url":d.get("source_url"),"content_ref":d["source_path"],"content_sha256":d["source_sha256"],
            "locator":{"source_sha256":d["source_sha256"],"snapshot_verified_at":stamp,"original_capture_time_unknown":True},
            "source_title":title,"source_version":d["version"],"captured_at":stamp,"status":"candidate","schema_version":"k6-evidence-v1"})
        ts["knowledge_documents"].append({"id":d["id"],"document_key":d["id"],"version":d["version"],"title":title,
            "evidence_id":d["evidence_id"],"content_sha256":d["source_sha256"],"document_kind":"manufacturer",
            "applicability":scope,"status":"draft","primary_language":primary,"languages_present":languages,
            "language_method":"mixed","language_review_status":"machine_annotated","body_status":"body_present",
            "language_annotation_id":stable_id("document-language",d["id"])})
        ts["language_annotations"].append({"id":stable_id("document-language",d["id"]),"document_id":d["id"],"annotation_target":"document",
            "target_content_sha256":d["source_sha256"],"primary_language":primary,"languages_present":languages,
            "recognizer_identity":{"scope":"aggregate_of_existing_extracted_source_regions_not_full_document_language_review"},
            "method":"mixed","review_status":"machine_annotated","annotation_version":"k6-existing-source-region-aggregate-v1"})
    indices=Counter()
    for c in chunks:
        language=c["language_annotations"]["content_language"];di=c["document_id"];index=indices[di];indices[di]+=1
        ts["knowledge_chunks"].append({"id":c["id"],"document_id":di,"chunk_key":c["legacy_chunk_id"],"chunk_index":index,
            "content":c["content"],"content_sha256":c["content_sha256"],"token_count":None,
            "locator":{"source_regions":c["source_regions"],"source_sha256":c["source_sha256"],"parent_unit_id":c["parent_unit_id"]},
            "chunker_version":c["projection_policy"],"language_tag":language["language_tag"],
            "languages_present":language["languages_present"],"language_method":language["method"],
            "language_review_status":language["review_status"],"source_regions":c["source_regions"],"language_annotation_id":stable_id("language",c["id"]),
            "embedding_text":c["embedding_text"],"embedding_text_sha256":c["embedding_text_sha256"],
            "representation_kind":c["representation_kind"],"conditions":c["conditions"],"usage_constraints":c.get("usage_constraints",[]),
            "dedup_evidence_id":c["dedup_evidence_id"],"facts_approved":False,"eligible_for_rule_use":False,"eligible_for_online":False})
        ts["language_annotations"].append({"id":stable_id("language",c["id"]),"document_id":di,"chunk_id":c["id"],
            "annotation_target":"chunk","target_content_sha256":c["content_sha256"],"primary_language":language["language_tag"],
            "languages_present":language["languages_present"],"recognizer_identity":{"method":language["method"],"hidden_human_review_claim":False},
            "confidence":None,"method":"mixed","review_status":language["review_status"],"annotation_version":language["method"]})
    for a in aliases:
        common={"id":a["id"],"language_tag":a["language_tag"],"scope_key":a["scope_key"],"normalizer_version":a["normalizer_version"],
            "status":"candidate","source_metadata":{**a["source_metadata"],"prepared_original_status":a["status"],"rehearsal_only":True},
            "review_note":"Inherited reviewed input; staged only, no publication approval."}
        if a["entity_layer"]=="product":ts["product_aliases"].append({**common,"product_id":a["product_id"],"alias_text":a["alias_text"],"normalized_alias":a["normalized_alias"],"alias_kind":a["alias_kind"]})
        elif a["entity_layer"]=="manufacturer":ts["manufacturer_aliases"].append({**common,"manufacturer_id":a["manufacturer_id"],"alias":a["alias_text"],"alias_key":a["normalized_alias"],"alias_kind":a["alias_kind"]})
        else:ts["search_terminology"].append({**common,"concept_id":a["concept_id"],"concept_key":a["scope_key"],"concept_kind":a["alias_kind"],"term_text":a["alias_text"],"normalized_term":a["normalized_alias"]})
    invocations={r["invocation_id"]:r for r in rows(prepared / "rerank-source-invocations.jsonl")}
    provenance=[]; cache_keys=[]
    dictionary_identity={"id":dictionary_id,"aliases_manifest_sha256":aliases_sha,"normalizer_version":"nfkc-casefold-whitespace-v1"}
    def cache_digest(value):return text_sha(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")))
    for candidate in rows(prepared / "translation-cache-candidates.jsonl"):
        source=candidate["source"];key=source["trace"]["cache_key"];rawpath=MAIN/"raw/chat-api"/(key+".json.gz")
        raw=json.load(gzip.open(rawpath,"rt",encoding="utf-8"));inv=raw["invocation"];invocations[inv["invocation_id"]]=inv
        package=source["package"];pivot=candidate["approval"]["pivot"]
        provenance.append({"invocation_id":inv["invocation_id"],"original_batch":MAIN.relative_to(ROOT).as_posix(),"raw_uri":rawpath.relative_to(ROOT).as_posix(),"raw_sha256":sha(rawpath)})
        key_identity={"legacy_request_identity":source["request_identity_sha256"],"protected_package_sha256":package["package_sha256"],"model_identity":source["profile"],"dictionary_identity":dictionary_identity,"prompt_version":package["policy"],"glossary_identity":package["glossary_identity"]}
        full_key=cache_digest(key_identity);cache_keys.append({"kind":"translation","cache_key":full_key,"identity":key_identity})
        ts["query_translation_cache"].append({"id":candidate["id"],"cache_key":full_key,"owner_scope":"public","visibility":"public",
            "resolved_query_sha256":text_sha(package["query"]),"source_language":source["source_language"],"target_language":"en",
            "protected_input_sha256":package["package_sha256"],"translated_query":pivot,"translated_sha256":text_sha(pivot),
            "validation_status":"rejected","validation_report":{"rehearsal_only":True,"k5_approval":candidate["approval"],"legacy_cache_key":key,"cache_identity":key_identity,"not_production_approved":True},
            "translation_identity_sha256":text_sha(json.dumps(source["profile"],sort_keys=True)),"prompt_version":package["policy"],
            "glossary_version":str(package["glossary_identity"]),"dictionary_release_id":dictionary_id,"query_policy_version":package["policy"],
            "source_invocation_id":inv["invocation_id"]})
    for r in rows(prepared / "rerank-cache-candidates.jsonl"):
        provenance.append({"invocation_id":r["source_invocation_id"],"original_batch":BGE.relative_to(ROOT).as_posix(),"raw_uri":r["raw_response_uri"],"raw_sha256":r["raw_response_sha256"]})
        key_identity={"legacy_request_cache_key":r["cache_key"],"query_sha256":r["query_sha256"],"model_identity":r["model_identity"],"ordered_candidates":r["ordered_candidates"],"publication_fingerprint":r["publication_fingerprint"],"dictionary_identity":dictionary_identity,"parameters":{"top_n":len(r["ordered_candidates"]),"return_documents":False}}
        full_key=cache_digest(key_identity);cache_keys.append({"kind":"rerank","cache_key":full_key,"identity":key_identity})
        ts["rerank_result_cache"].append({"id":r["id"],"cache_key":full_key,"owner_scope":"public","status":"rejected",
            "query_sha256":r["query_sha256"],"ordered_candidates":r["ordered_candidates"],"scores":r["results"],
            "rerank_identity_sha256":text_sha(json.dumps(r["model_identity"],sort_keys=True)),"request_parameters_sha256":text_sha(json.dumps({"top_n":len(r["ordered_candidates"]),"return_documents":False},sort_keys=True)),
            "publication_fingerprint":r["publication_fingerprint"],"source_request_seconds":r["source_request_seconds"],"source_invocation_id":r["source_invocation_id"],
            "raw_response_uri":r["raw_response_uri"],"raw_response_sha256":r["raw_response_sha256"]})
    subset_path=batch/"metadata/source-invocation-subset.json"
    subset={"scope":"selected_existing_cache_source_invocations_not_full_account_billing_ledger","sources":sorted(provenance,key=lambda r:r["invocation_id"])}
    subset_path.write_text(json.dumps(subset,ensure_ascii=False,sort_keys=True,indent=2)+"\n",encoding="utf-8")
    write_rows(batch/"metadata/cache-key-map.jsonl",cache_keys)
    subset_sha=sha(subset_path)
    for inv in invocations.values():
        usage=inv.get("usage") or {};stage=inv.get("stage","");purpose="translation" if "translation" in stage else "rerank"
        ts["model_invocations"].append({"id":inv["invocation_id"],"purpose":purpose,"provider":inv.get("provider") or ("siliconflow" if purpose=="rerank" else "deepseek"),
            "model":inv["model_requested"],"requested_model":inv["model_requested"],"returned_model":inv.get("model_returned"),
            "provider_request_id":inv.get("request_id"),"request_hash":inv["input_sha256"],"state":inv["status"],"input_tokens":usage.get("prompt_tokens"),
            "output_tokens":usage.get("completion_tokens"),"cached_input_tokens":usage.get("prompt_cache_hit_tokens"),"started_at":inv["started_at"],
            "call_id":inv["invocation_id"],"offline_batch_ref":subset_path.relative_to(ROOT).as_posix(),
            "offline_batch_sha":subset_sha,"attempt_index":inv.get("attempt",1)-1,"usage_source":"reported" if usage else "unknown",
            "usage_completeness":"partial" if usage else "unknown","known_fields":{k:True for k in usage},"raw_usage":usage,
            "environment":"k6-isolated-rehearsal","project_ref":"oria","cost_kind":"unknown"})
    for name in ("policy_versions","index_publications"):
        path=prepared/"root-tables"/(name+".jsonl")
        ts[name]=rows(path) if path.exists() else []
    table_files=[]
    order=("catalog_publications","dictionary_releases","policy_versions","index_publications","model_invocations","manufacturer_aliases","product_aliases","search_terminology","evidence_records","knowledge_documents","knowledge_chunks","language_annotations","chunk_translations","query_translation_cache","rerank_result_cache")
    for name in order:
        entry=write_rows(prepared/"tables"/(name+".jsonl"),ts[name]);entry["table"]=name;entry["path"]=(prepared/"tables"/(name+".jsonl")).relative_to(batch).as_posix();table_files.append(entry)
    manifest={"schema_version":1,"stage_only":True,"production_approved":False,"tables":table_files,
        "empty_table_reasons":{"catalog_publications":"knowledge-only rehearsal, existing catalog unchanged", "chunk_translations":"query pivots are not document translations"},
        "logical_inventory_sha256":sha(batch/"metadata/admission-inventory.json"),"source_baseline_sha256":catalog_sha,"new_model_calls":0}
    (prepared/"import-manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return manifest
