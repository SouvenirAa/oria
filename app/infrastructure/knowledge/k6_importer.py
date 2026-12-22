"""Stage-only K6 import restricted to the explicitly provisioned rehearsal DB."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import gzip
import json
import math
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import asyncpg

HOST = "127.0.0.1"
PORT = 55543
DATABASE = "oria_k6_rehearsal_20261029"
ROLE = "oria_k6"
GUARD_TOKEN = "k6-preflight-20261029-7bf7d39e"
ROOT = Path(__file__).resolve().parents[3]
IMPORT_TABLES = frozenset(("catalog_publications", "evidence_records", "knowledge_documents",
    "knowledge_chunks", "language_annotations", "chunk_translations", "manufacturer_aliases",
    "product_aliases", "search_terminology", "dictionary_releases", "index_publications",
    "policy_versions", "model_invocations", "query_translation_cache", "rerank_result_cache"))


def validate_target(dsn):
    parsed = urlsplit(dsn)
    if (parsed.scheme not in ("postgresql", "postgres") or parsed.hostname != HOST
            or parsed.port != PORT or parsed.path != "/" + DATABASE
            or parsed.username != ROLE or parsed.query or parsed.fragment):
        raise ValueError("Only the fixed independent K6 rehearsal target is allowed")


async def connect_rehearsal(dsn):
    validate_target(dsn)
    connection = await asyncpg.connect(dsn, timeout=5,
                                      server_settings={"default_transaction_read_only": "on"})
    try:
        name = await connection.fetchval("SELECT current_database()")
        token = await connection.fetchval("SELECT token FROM public._k6_rehearsal_guard")
        if name != DATABASE or token != GUARD_TOKEN:
            raise ValueError("K6 rehearsal database sentinel mismatch")
        await connection.execute("SET default_transaction_read_only = off")
        await connection.set_type_codec("jsonb", schema="pg_catalog", format="binary",
            encoder=lambda value: b"\x01" + json.dumps(value).encode("utf-8"),
            decoder=lambda value: json.loads(value[1:]))
        await connection.set_type_codec("json", schema="pg_catalog", format="binary",
            encoder=lambda value: json.dumps(value).encode("utf-8"), decoder=json.loads)
        return connection
    except BaseException:
        await connection.close()
        raise


def package_rows(batch, manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    tables = []
    for entry in manifest["tables"]:
        path = (batch / entry["path"]).resolve()
        if not path.is_relative_to(batch.resolve()):
            raise ValueError("Prepared path escapes batch")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("Prepared input SHA mismatch: " + entry["table"])
        rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
        if len(rows) != entry["count"] or len({r["id"] for r in rows}) != len(rows):
            raise ValueError("Prepared row count or identity mismatch")
        tables.append((entry["table"], rows))
    if len({name for name, _ in tables}) != len(tables):
        raise ValueError("Duplicate table in package")
    return tables


def stage_only(table, row):
    for flag in ("eligible_for_import", "eligible_for_online", "eligible_for_rule_use", "facts_approved"):
        if flag in row and row[flag] is not False:
            raise ValueError("Rehearsal cannot upgrade production permission: " + flag)
    if row.get("state") in ("active", "published") or row.get("status") in ("active", "published"):
        raise ValueError("Rehearsal cannot publish or activate")
    if row.get("activated_at") is not None or row.get("published_at") is not None:
        raise ValueError("Rehearsal cannot set publication timestamps")


def typed_value(value, pg_type):
    if value is None:
        return None
    if pg_type == "uuid":
        return UUID(value)
    if pg_type in ("timestamp", "timestamptz", "date"):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    if pg_type == "numeric":
        return Decimal(str(value))
    return value


def validate_cache_closure(row, chunks):
    candidates, scores = row["ordered_candidates"], row["scores"]
    ids = [item["id"] for item in candidates]
    if not 1 <= len(ids) <= 40 or len(set(ids)) != len(ids):
        raise ValueError("Invalid cache candidate identity closure")
    if any(chunks.get(item["id"]) != item["content_sha256"] for item in candidates):
        raise ValueError("Cache candidate content identity mismatch")
    if (len(scores) != len(ids) or any(type(item.get("index")) is not int for item in scores)
            or sorted(item["index"] for item in scores) != list(range(len(ids)))):
        raise ValueError("Invalid cache score index closure")
    if any(type(item.get("relevance_score")) not in (int, float)
           or not math.isfinite(item["relevance_score"]) for item in scores):
        raise ValueError("Invalid cache score value")


def validate_chunk_content(row, source_sha):
    for text, digest in (("content", "content_sha256"), ("embedding_text", "embedding_text_sha256")):
        if hashlib.sha256(row[text].encode("utf-8")).hexdigest() != row[digest]:
            raise ValueError("Chunk text content SHA mismatch: " + text)
    if not row["source_regions"]:
        raise ValueError("Chunk source region missing")
    for region in row["source_regions"]:
        if not isinstance(region, dict) or (region.get("source_sha256") is not None
                                           and region["source_sha256"] != source_sha):
            raise ValueError("Chunk source region belongs to another document")
        if "page_index" in region and "page_number" in region:
            if region["page_number"] != region["page_index"] + 1:
                raise ValueError("Physical page index/number mismatch")


def validate_cache_raw(row):
    path = (ROOT / row["raw_response_uri"]).resolve()
    if not path.is_relative_to((ROOT / "data/knowledge/batches").resolve()):
        raise ValueError("Raw response path outside knowledge archives")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != row["raw_response_sha256"]:
        raise ValueError("Raw response archive SHA mismatch")
    record = json.loads(gzip.decompress(raw))
    request = record["request"]["payload"]
    hashes = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in request["documents"]]
    if hashes != [item["content_sha256"] for item in row["ordered_candidates"]]:
        raise ValueError("Cache ordered candidates differ from actual request")
    if hashlib.sha256(request["query"].encode("utf-8")).hexdigest() != row["query_sha256"]:
        raise ValueError("Cache query differs from actual request")
    if record["response"]["results"] != row["scores"]:
        raise ValueError("Cache scores differ from actual response")


async def import_package(connection, batch, manifest_path, *, allowed_tables, fail_after_table=None):
    """One transaction for all tables; existing IDs must match every supplied field."""
    if (await connection.fetchval("SELECT current_database()") != DATABASE
            or await connection.fetchval("SELECT token FROM public._k6_rehearsal_guard") != GUARD_TOKEN):
        raise ValueError("K6 rehearsal database sentinel mismatch")
    tables = package_rows(batch, manifest_path)
    counts = {}
    async with connection.transaction():
        await connection.execute("SET CONSTRAINTS ALL DEFERRED")
        for name, rows in tables:
            if name not in IMPORT_TABLES or name not in allowed_tables:
                raise ValueError("Table outside K6 import contract: " + name)
            # Identifiers come from the schema allow-list, never arbitrary file SQL.
            columns = await connection.fetch("SELECT column_name, udt_name, numeric_scale FROM information_schema.columns "
                                             "WHERE table_schema='public' AND table_name=$1", name)
            types = {r["column_name"]: r["udt_name"] for r in columns}
            scales = {r["column_name"]: r["numeric_scale"] for r in columns if r["udt_name"] == "numeric"}
            if name == "knowledge_chunks":
                sources = {str(r["id"]): r["content_sha256"] for r in await connection.fetch(
                    "SELECT d.id,e.content_sha256 FROM knowledge_documents d JOIN evidence_records e ON e.id=d.evidence_id")}
                for row in rows:
                    if row["document_id"] not in sources:
                        raise ValueError("Chunk document identity missing")
                    validate_chunk_content(row, sources[row["document_id"]])
            if name == "rerank_result_cache":
                chunks = {str(r["id"]): r["embedding_text_sha256"] for r in await connection.fetch(
                    "SELECT id,embedding_text_sha256 FROM knowledge_chunks")}
                for row in rows:
                    validate_cache_closure(row, chunks)
                    validate_cache_raw(row)
            inserted, existing = 0, 0
            grouped = defaultdict(list)
            for row in rows:
                stage_only(name, row)
                if not set(row) <= types.keys():
                    raise ValueError("Unknown prepared fields: " + name)
                grouped[tuple(sorted(row))].append(row)
            for fields, group in grouped.items():
                selected = ",".join('"' + key + '"' for key in fields)
                for start in range(0, len(group), 1000):
                    part = group[start:start+1000]
                    stored = {str(r["id"]): r for r in await connection.fetch(
                        f'SELECT {selected} FROM "{name}" WHERE id=ANY($1::uuid[])',
                        [UUID(r["id"]) for r in part])}
                    pending = []
                    for row in part:
                        converted = {key: typed_value(row[key], types[key]) for key in fields}
                        for key, scale in scales.items():
                            if converted.get(key) is not None and scale is not None:
                                converted[key] = converted[key].quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
                        values = tuple(converted[key] for key in fields)
                        old = stored.get(row["id"])
                        if old is not None:
                            if any(old[key] != value for key, value in zip(fields, values)):
                                raise ValueError("Existing ID content conflict: " + name + "/" + row["id"])
                            existing += 1
                        else:
                            pending.append(values)
                    if pending:
                        await connection.copy_records_to_table(name, records=pending, columns=fields)
                        inserted += len(pending)
            counts[name] = {"inserted": inserted, "unchanged": existing, "input": len(rows)}
            if name == fail_after_table:
                raise RuntimeError("Injected K6 transaction failure")
    return counts
