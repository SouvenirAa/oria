"""Pure helpers for the isolated K5 integration; no provider or database imports."""
from collections import defaultdict
import hashlib
import json
import statistics

from app.infrastructure.knowledge.k5_retrieval import retrieval_metrics, weighted_rrf


POLICY_VERSION = "k5-offline-approved-alias-dev-fusion-v1"
GRID = tuple((weight, k, cap) for weight in (0.5, 0.75, 0.9, 0.95)
             for k in (20, 60) for cap in (None, 4))


def request_identity(url, model, query, documents):
    """Exact legacy request envelope; order, conditions and whitespace are identity."""
    request = {"url": url, "payload": {"model": model,
        "input": {"query": query, "documents": documents},
        "parameters": {"top_n": len(documents), "return_documents": False}}}
    encoded = json.dumps(request, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return request, hashlib.sha256(encoded).hexdigest()


def diversify(ranking, documents, cap):
    """Defer excess same-document hits, retain them and keep different row evidence."""
    if cap is None:
        return list(ranking)
    counts, prefix, deferred = defaultdict(int), [], []
    for item in ranking:
        key = documents[item[0]]
        (prefix if counts[key] < cap else deferred).append(item)
        counts[key] += 1
    return prefix + deferred


def fuse(row, params, documents, canonical=None):
    weight, k, cap = params
    dense = diversify(row["dense"], documents, cap)
    lexical = diversify(row["lexical"], documents, cap)
    return weighted_rrf(dense, lexical, k=k, dense_weight=weight,
                        lexical_weight=1 - weight, canonical=canonical)


def score_rows(rows, ranker):
    measured = [retrieval_metrics([i for i, _ in ranker(row)], row["qrels"])
                for row in rows]
    valid = [m for m in measured if m["answerable"]]
    return {"queries": len(rows), "answerable_queries": len(valid),
            **{name: statistics.fmean(m[key] for m in valid) if valid else None
               for name, key in (("recall20", "recall"), ("mrr", "mrr"), ("ndcg10", "ndcg"))}}


def select_dev_policy(rows, documents, canonical=None):
    """Reject rather than accidentally tune on held-out queries. Gold is anchor-relative."""
    if not rows or any(row.get("split") != "dev" for row in rows):
        raise ValueError("Policy selection accepts dev rows only")
    candidates = []
    for params in GRID:
        metrics = score_rows(rows, lambda row: fuse(row, params, documents, canonical))
        candidates.append({"params": list(params), **metrics})
    if not candidates[0]["answerable_queries"]:
        raise ValueError("No answerable dev judgments")
    # Ties prefer no diversity intervention and the original k=60; no test signal.
    winner = max(candidates, key=lambda c: (c["ndcg10"], c["recall20"],
                                           c["params"][2] is None, c["params"][1] == 60))
    return {"version": POLICY_VERSION, "selected_params": winner["params"],
            "selection_split": "dev", "objective": "ndcg10_then_recall20",
            "candidate_policies": candidates, "test_used_for_selection": False,
            "judgment_scope": "frozen_anchor_relative_not_complete_candidate_pool",
            "production_approved": False}


def vector_identity_check(profile, questions, chunk_ids, chunks, query_rows):
    """A language payload overlay does not change an embedding input."""
    for manifest in (profile, questions):
        if (manifest.get("model") != "qwen3.7-text-embedding"
                or manifest.get("dimension") != 1024
                or manifest.get("encoding_protocol") != "openai-compatible/plain-text-v1"
                or manifest.get("errors")):
            raise ValueError("Invalid or incomplete main-model identity")
    if profile["endpoint"].rstrip("/") != questions["endpoint"].rstrip("/"):
        raise ValueError("Different vector spaces")
    if chunk_ids != [c["chunk_id"] for c in chunks] or profile["count"] != len(chunks):
        raise ValueError("Document vector row identity mismatch")
    if questions["query_ids"] != [q["query_id"] for q in query_rows]:
        raise ValueError("Query vector row identity mismatch")
    text_sha = hashlib.sha256(json.dumps([q["query"] for q in query_rows],
                                        ensure_ascii=False).encode()).hexdigest()
    if questions["query_text_sha256"] != text_sha:
        raise ValueError("Query text changed")
    for chunk in chunks:
        if hashlib.sha256(chunk["embedding_text"].encode()).hexdigest() != chunk["embedding_text_sha256"]:
            raise ValueError("Embedding input changed")


def source_direction(row, chunks):
    """Describe the actual supported chunk's source language, not generated scope text."""
    tags = set()
    for chunk_id, grade in row["qrels"].items():
        if grade < 2 or chunk_id not in chunks:
            continue
        value = chunks[chunk_id].get("language_annotations", {}).get("source_language", {})
        tags.add(value.get("language_tag", "und"))
    return "+".join(sorted(tags)) or "no_judged_evidence"
