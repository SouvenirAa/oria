"""K3 review queues and coverage, without approving facts or writing a database."""
from collections import Counter
from pathlib import Path
from .contracts import identity
from .k3_pipeline import rows,save,write_jsonl


def report_prepared(batch, prepared=None):
    batch=Path(batch).resolve();prepared=Path(prepared).resolve() if prepared else batch/"prepared"
    report=batch/"reports/coverage-and-review.json"
    queue_path=prepared/"review-queue.jsonl"
    if report.exists() or queue_path.exists():
        raise ValueError("Review report already exists; preserve it and use a fresh run")
    documents={x["document_id"]:x for x in rows(prepared/"documents.jsonl")}
    scopes={x["document_id"]:x for x in rows(prepared/"applicability.jsonl")}
    queue=[];seen=set()
    def add(doc,kind,reason,regions=(),extra=None):
        key=identity("k3-review",doc.get("document_id"),kind,reason)
        if key in seen:return
        seen.add(key)
        queue.append({"review_id":key,"document_id":doc.get("document_id"),"document_version":doc.get("document_version"),
            "source_sha256":doc.get("source_sha256"),"source_path":doc.get("source_path"),"kind":kind,"reason":reason,
            "source_regions":list(regions),"review_status":"pending","facts_approved":False,"eligible_for_import":False,**(extra or {})})
    exact_products=set();range_products=set();mentioned_products=set();scope_counts=Counter();association_counts=Counter()
    for doc_id,doc in documents.items():
        scope=scopes[doc_id];scope_counts[scope["status"]]+=1
        for issue in doc.get("issues",[]):add(doc,"source_or_parse",issue)
        for issue in scope.get("issues",[]):add(doc,"identity_or_scope",issue)
        if doc["parse_status"] in {"no_body","parse_failed"}:add(doc,"body_unavailable",doc["parse_status"])
        for match in scope.get("matches",[]):
            association_counts[match["status"]]+=1
            (exact_products if match["status"]=="exact" else range_products).add(match["product_id"])
            if match["status"]!="exact":add(doc,"identity_or_scope",match["status"]+"_requires_subject_and_variant_review",match.get("source_regions",[]))
        mentioned_products.update(x["product_id"] for x in scope.get("mentions",[]))
    pending_language_spans=0
    for profile in rows(prepared/"language-profiles.jsonl"):
        spans=profile.get("language_spans",[])
        pending_language_spans+=sum(x.get("review_status")!="approved" for x in spans)
        if spans:add(documents[profile["document_id"]],"language","element_or_table_language_pending_review")
    ocr=Counter()
    for item in rows(prepared/"ocr-queue.jsonl"):
        state=item.get("status","pending");ocr[state]+=1
        if state!="skip_no_raster_or_vector_page":
            add(documents[item["document_id"]],"ocr_or_visual",state,item.get("source_regions",[]))
    assets=Counter();asset_documents=Counter()
    for figure in rows(prepared/"figures.jsonl"):
        assets[figure.get("asset_status","unknown")]+=1
        if figure.get("asset_status")=="not_archived":asset_documents[figure["document_id"]]+=1
    relevance_path=batch/"metadata/source-relevance-reviews.jsonl"
    relevance=[]
    if relevance_path.exists():
        by_sha={x["source_sha256"]:x for x in documents.values()}
        for review in rows(relevance_path):
            doc=by_sha[review["source_sha256"]]
            relevance.append({**review,"document_id":doc["document_id"],"document_version":doc["document_version"],
                              "facts_approved":False,"eligible_for_import":False})
            add(doc,"source_relevance",review["decision"],extra={"review_basis":"metadata/source-relevance-reviews.jsonl"})
    groups=Counter(x["k3_status"] for x in rows(prepared/"group-statuses.jsonl"))
    summary={"source_representations":len(documents),"parse_statuses":dict(Counter(x["parse_status"] for x in documents.values())),
        "formats":dict(Counter(x.get("format",x.get("source_format","unknown")) for x in documents.values())),
        "audit_group_statuses":dict(groups),"subject_identity_statuses":dict(scope_counts),
        "subject_association_statuses":dict(association_counts),"distinct_exact_subject_products":len(exact_products),
        "distinct_nonexact_subject_products":len(range_products),"distinct_mention_only_products":len(mentioned_products),
        "identity_scope_is_not_compatibility_approval":True,"pending_language_spans":pending_language_spans,
        "ocr_queue_statuses":dict(ocr),"figure_asset_statuses":dict(assets),"documents_missing_linked_assets":len(asset_documents),
        "review_queue_entries":len(queue),"review_queue_kinds":dict(Counter(x["kind"] for x in queue)),
        "source_relevance_exclusions":sum(x["decision"]=="exclude_entire_source_from_K4_content" for x in relevance),
        "source_page_scope_reviews":sum(x["decision"]=="page_scope_review_required" for x in relevance),
        "facts_approved":0,"chunks_generated":0,"database_connections":0,"embedding_calls":0,
        "scope":"K3 technical preparation and review handoff; no automatic source truth or compatibility approval"}
    write_jsonl(queue_path,queue)
    write_jsonl(prepared/"source-content-controls.jsonl",relevance)
    save(report,summary)
    return summary
