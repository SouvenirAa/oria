"""Frozen-vector knowledge projection and guarded aliases; never calls models."""
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from qdrant_client import QdrantClient, models

ROOT = Path(__file__).resolve().parents[3]
BATCH = ROOT / "data/knowledge/batches/k6-production-20261029"
PREFLIGHT = ROOT / "data/knowledge/batches/k6-import-rehearsal-20261029"
URL = "http://127.0.0.1:16333"
COLLECTION = "oria_knowledge_qwen37_1024_k6_20261029"
ALIAS = "oria_knowledge_public"
DRILL_ALIAS = "oria_knowledge_k6_20261029_rollback_drill"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lines(path):
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


def require(value, message):
    if not value:
        raise ValueError(message)


def client():
    return QdrantClient(url=URL, timeout=90, check_compatibility=False, trust_env=False)


def load_bundle(batch=BATCH):
    require(batch.resolve() == BATCH.resolve(), "Only fixed production batch is allowed")
    manifest = load(batch / "prepared/import-manifest.json")
    for entry in manifest["tables"]:
        path = (batch / entry["path"]).resolve()
        require(path.is_relative_to(batch.resolve()) and sha(path) == entry["sha256"],
                "Formal prepared table fingerprint mismatch")
    tables = batch / "prepared/tables"
    publication = lines(tables / "index_publications.jsonl")
    require(len(publication) == 1, "Expected one knowledge publication")
    publication = publication[0]
    require(publication["vector_collection"] == COLLECTION and publication["index_kind"] == "knowledge"
            and publication["scope"] == "public", "Wrong publication collection/scope")
    require(publication["embedding_model"] == "qwen3.7-text-embedding" and
            publication["embedding_dimension"] == 1024, "Wrong publication vector space")
    chunks = lines(tables / "knowledge_chunks.jsonl")
    documents = {row["id"]: row for row in lines(tables / "knowledge_documents.jsonl")}
    evidence = {row["id"]: row for row in lines(tables / "evidence_records.jsonl")}
    mapping = lines(PREFLIGHT / "prepared/vector-row-map.jsonl")
    plan = load(PREFLIGHT / "prepared/index-build-plan.json")
    vector_path = ROOT / plan["vectors"]["path"]
    require(sha(vector_path) == plan["vectors"]["sha256"], "Frozen vector bytes changed")
    require(sha(PREFLIGHT / "prepared/vector-row-map.jsonl") == plan["row_mapping"]["sha256"],
            "Vector row mapping changed")
    vectors = np.load(vector_path, mmap_mode="r", allow_pickle=False)
    require(vectors.shape == (19553, 1024) and vectors.dtype == np.float32 and np.isfinite(vectors).all(),
            "Invalid frozen vector matrix")
    require((np.linalg.norm(vectors, axis=1) > 0).all(), "Zero vectors")
    by_id = {row["id"]: row for row in chunks}
    require(len(by_id) == len(chunks) == len(mapping) == 19553, "Missing/duplicate formal chunks")
    identity = {
        "publication_id": publication["id"], "collection": COLLECTION,
        "vector_matrix_sha256": plan["vectors"]["sha256"],
        "vector_row_map_sha256": plan["row_mapping"]["sha256"],
        "table_sha256": {name: sha(tables / (name + ".jsonl")) for name in
            ("knowledge_chunks", "knowledge_documents", "evidence_records", "index_publications",
             "dictionary_releases", "policy_versions")},
        "sparse_artifact_key": publication["sparse_artifact_key"],
        "sparse_artifact_sha256": sha(ROOT / publication["sparse_artifact_key"]),
        "alias_release_sha256": publication["alias_release_sha256"],
        "rrf_policy_version": publication["rrf_policy_version"],
        "query_policy_version": publication["query_policy_version"],
        "rerank_policy_version": publication["rerank_policy_version"],
        "embedding_identity": publication["embedding_identity"],
    }
    identity_sha = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    payloads, ids = {}, []
    for i, row in enumerate(mapping):
        cid = row["knowledge_chunk_id"]
        require(row["vector_row"] == i and cid in by_id, "Vector row/UUID mismatch")
        chunk = by_id[cid]
        require(chunk["chunk_key"] == row["legacy_chunk_id"] and
                chunk["embedding_text_sha256"] == row["embedding_text_sha256"], "Legacy/vector identity mismatch")
        require(hashlib.sha256(chunk["content"].encode()).hexdigest() == chunk["content_sha256"] and
                hashlib.sha256(chunk["embedding_text"].encode()).hexdigest() == chunk["embedding_text_sha256"],
                "Chunk text hash mismatch")
        require(chunk["eligible_for_online"] is True and chunk["eligible_for_rule_use"] is False
                and chunk["facts_approved"] is False, "Only admitted explanations, never facts/rules")
        doc = documents[chunk["document_id"]]
        source = evidence[doc["evidence_id"]]
        require(source["visibility"] == "public" and source["user_id"] is None,
                "Private evidence cannot enter public collection")
        p = {key: value for key, value in chunk.items() if key not in ("content", "embedding_text")}
        p.update(index_kind="knowledge", scope="public", publication_id=publication["id"],
                 projection_identity_sha256=identity_sha, source_evidence_id=source["id"],
                 source_document_sha256=doc["content_sha256"], source_uri=source["content_ref"],
                 source_sha256=source["content_sha256"], source_url=source["source_url"],
                 alias_release_sha256=publication["alias_release_sha256"])
        ids.append(cid)
        payloads[cid] = p
    return dict(identity=identity, identity_sha256=identity_sha, ids=ids, payloads=payloads,
                vectors=vectors, publication=publication)


def payload_equal(actual, expected, path=(), float_stats=None):
    if type(actual) is not type(expected):
        return False
    if not isinstance(actual, (dict, list)) and actual == expected:
        return True
    if isinstance(actual, float):
        allowed = (any(key in path for key in ("bbox", "bbox_norm", "original_bbox", "normalized_bbox"))
                   and math.isfinite(actual) and math.isfinite(expected) and abs(actual-expected)<=1e-12)
        if allowed and float_stats is not None:
            float_stats["coordinates"] += 1
            float_stats["maximum_error"] = max(float_stats["maximum_error"],abs(actual-expected))
        return allowed
    if isinstance(actual, dict):
        return actual.keys() == expected.keys() and all(
            payload_equal(actual[key], expected[key], path+(key,), float_stats) for key in actual)
    if isinstance(actual, list):
        return len(actual) == len(expected) and all(
            payload_equal(a, b, path+(i,), float_stats) for i, (a, b) in enumerate(zip(actual, expected)))
    return False


def audit_points(c, bundle):
    info = c.get_collection(COLLECTION)
    params = info.config.params.vectors
    require(params.size == 1024 and params.distance == models.Distance.COSINE, "Wrong collection vector space")
    require(c.count(COLLECTION, exact=True).count == len(bundle["ids"]), "Point count mismatch")
    row_by_id = {cid: i for i, cid in enumerate(bundle["ids"])}
    seen, offset, maximum_error, float_roundtrip_points = set(), None, 0.0, 0
    float_stats = {"coordinates": 0,"maximum_error":0.0}
    while True:
        points, offset = c.scroll(COLLECTION, offset=offset, limit=128, with_payload=True, with_vectors=True)
        for point in points:
            cid = str(point.id)
            require(cid in row_by_id and cid not in seen, "Unexpected/duplicate point UUID")
            expected_payload = bundle["payloads"][cid]
            require(payload_equal(point.payload, expected_payload, float_stats=float_stats),
                    "Point payload/permission/release mismatch")
            float_roundtrip_points += int(point.payload != expected_payload)
            expected = bundle["vectors"][row_by_id[cid]].astype(np.float64)
            expected /= np.linalg.norm(expected)
            actual = np.asarray(point.vector, dtype=np.float64)
            require(actual.shape == (1024,) and np.isfinite(actual).all(), "Invalid stored vector")
            error = float(np.max(np.abs(expected - actual)))
            require(error < 2e-6, "Stored vector differs from frozen source")
            maximum_error = max(maximum_error, error)
            seen.add(cid)
        if offset is None:
            break
    require(len(seen) == len(bundle["ids"]), "Incomplete scroll")
    return {"passed": True, "count": len(seen), "all_payload_fields_checked": True,
            "all_vector_coordinates_checked": True, "max_normalized_coordinate_error": maximum_error,
            "bbox_json_float_roundtrip_points": float_roundtrip_points,
            "bbox_float_tolerance": {"absolute": 1e-12, "relative": 0},
            "bbox_json_float_roundtrip_coordinates": float_stats["coordinates"],
            "bbox_json_maximum_absolute_error": float_stats["maximum_error"],
            "other_payload_values_compared_exactly": True}


def build(c, bundle):
    if c.collection_exists(COLLECTION):
        return {"existing_collection_reused": True, "audit": audit_points(c, bundle)}
    c.create_collection(COLLECTION, vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE))
    for start in range(0, len(bundle["ids"]), 128):
        group = bundle["ids"][start:start + 128]
        c.upsert(COLLECTION, models.Batch(ids=group, vectors=bundle["vectors"][start:start+len(group)].tolist(),
                  payloads=[bundle["payloads"][cid] for cid in group]), wait=True)
    return {"existing_collection_reused": False, "audit": audit_points(c, bundle)}


def snapshot_alias(c, alias=ALIAS):
    require(alias in (ALIAS, DRILL_ALIAS), "Alias outside owned knowledge namespace")
    return next((a.collection_name for a in c.get_aliases().aliases if a.alias_name == alias), None)


def set_alias(c, target, *, expected_previous, alias=ALIAS):
    require(target is None or target == COLLECTION, "Only this new knowledge collection can be activated")
    _replace_alias(c, target, expected_previous=expected_previous, alias=alias)


def _replace_alias(c, target, *, expected_previous, alias):
    require(alias in (ALIAS, DRILL_ALIAS), "Alias outside owned knowledge namespace")
    current = snapshot_alias(c, alias)
    require(current == expected_previous, "Alias changed since snapshot; refuse overwrite")
    actions = []
    if current is not None:
        actions.append(models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias)))
    if target is not None:
        actions.append(models.CreateAliasOperation(create_alias=models.CreateAlias(collection_name=target, alias_name=alias)))
    if actions:
        c.update_collection_aliases(change_aliases_operations=actions)
    require(snapshot_alias(c, alias) == target, "Alias postcondition failed")


def restore_alias(c, previous, *, alias=ALIAS):
    # Restore only if the current value is still this task's collection.
    current = snapshot_alias(c, alias)
    if current == previous:
        return
    require(current == COLLECTION, "Concurrent alias update; do not overwrite")
    _replace_alias(c, previous, expected_previous=current, alias=alias)
