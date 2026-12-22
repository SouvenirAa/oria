"""Explicit public knowledge release; no model calls or environment DSN fallback."""
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
import asyncpg
from app.infrastructure.knowledge.k6_importer import (IMPORT_TABLES, package_rows, typed_value,
    validate_chunk_content, validate_cache_closure, validate_cache_raw)
from app.infrastructure.knowledge.k6_preparation import ROOT, sha, stable_id

BATCH = ROOT / "data/knowledge/batches/k6-production-20261029"
PREFLIGHT = ROOT / "data/knowledge/batches/k6-import-rehearsal-20261029"
VERSION = "k6-production-20261029-v1"
INDEX_ID = stable_id("index", VERSION)
DICTIONARY_ID = stable_id("dictionary", VERSION)
POLICY_ID = stable_id("policy", VERSION)


def validate_target(dsn):
    p = urlsplit(dsn)
    if (p.scheme not in ("postgres", "postgresql") or p.hostname != "127.0.0.1"
        or p.port != 55433 or p.path != "/oria" or p.username != "oria" or p.query or p.fragment):
        raise ValueError("Only explicit formal Oria localhost target allowed")


def backup_gate(batch=BATCH):
    m = json.loads((batch / "metadata/backup-verified.json").read_text(encoding="utf-8"))
    if (m.get("database") != "oria" or m.get("source_revision") != "20261022_0006"
        or not m.get("restored_fingerprints_equal") or not m.get("restore_verified", m.get("passed"))):
        raise ValueError("Verified pre-migration formal backup required")
    for key, digest in (("backup_path", "backup_sha256"), ("baseline_path", "baseline_sha256")):
        path = (ROOT / m[key]).resolve()
        if not path.is_relative_to(batch.resolve()) or sha(path) != m[digest]:
            raise ValueError("Formal backup/baseline identity mismatch")
    return m


async def connect_formal(dsn):
    validate_target(dsn)
    c = await asyncpg.connect(dsn, timeout=5, server_settings={"default_transaction_read_only":"on"})
    if await c.fetchval("SELECT current_database()") != "oria" or await c.fetchval("SELECT current_user") != "oria":
        await c.close()
        raise ValueError("Formal database identity mismatch")
    await c.set_type_codec("jsonb", schema="pg_catalog", format="binary",
        encoder=lambda v: b"\x01" + json.dumps(v).encode(), decoder=lambda v: json.loads(v[1:]))
    await c.set_type_codec("json", schema="pg_catalog", format="binary",
        encoder=lambda v: json.dumps(v).encode(), decoder=json.loads)
    return c


async def check_business(c, batch=BATCH):
    gate = backup_gate(batch)
    baseline = json.loads((ROOT / gate["baseline_path"]).read_text(encoding="utf-8"))
    result = {}
    for table, before in baseline.items():
        fields = before["fields"]
        if any(not x.replace("_", "").isalnum() for x in [table] + fields):
            raise ValueError("Invalid baseline identifiers")
        where = " WHERE id=ANY($1::uuid[])" if "original_ids" in before else ""
        args = [[UUID(x) for x in before["original_ids"]]] if where else []
        columns = ",".join('"'+x+'"' for x in fields)
        q = "SELECT count(*) AS count, md5(coalesce(string_agg(h,'' ORDER BY h),'')) AS sorted_row_md5 FROM (SELECT md5(to_jsonb(t)::text) AS h FROM (SELECT " + columns + ' FROM "' + table + '"' + where + ") t) s"
        found = dict(await c.fetchrow(q, *args))
        result[table] = found == {k:before[k] for k in ("count", "sorted_row_md5")}
    if not all(result.values()):
        raise ValueError("Legacy business fingerprints changed: " + str([k for k,v in result.items() if not v]))
    return result


def production_row(table, row):
    if row.get("facts_approved") or row.get("eligible_for_rule_use"):
        raise ValueError("Knowledge release cannot approve hardware facts")
    if row.get("state") == "active" or row.get("status") == "published":
        raise ValueError("Import cannot activate a release")
    if table == "knowledge_chunks" and row.get("eligible_for_online") is not True:
        raise ValueError("Explicit explanation admission required")


async def import_formal(c, batch=BATCH, fail_after_table=None):
    if await c.fetchval("SELECT current_database()") != "oria":
        raise ValueError("Not formal Oria")
    backup_gate(batch)
    await check_business(c, batch)
    if await c.fetchval("SELECT version_num FROM alembic_version") != "20261029_0007":
        raise ValueError("Migrate verified 0007 before import")
    path = batch / "prepared/import-manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("production_approved") is not True or manifest["source_preflight_release_sha256"] != sha(PREFLIGHT / "release-manifest.json"):
        raise ValueError("Formal admission manifest identity mismatch")
    if sha(ROOT / manifest["admission_path"]) != manifest["admission_sha256"]:
        raise ValueError("Admission report changed")
    tables = package_rows(batch, path)
    await c.execute("SET default_transaction_read_only=off")
    counts = {}
    async with c.transaction():
        await c.execute("SELECT pg_advisory_xact_lock(63420261029)")
        await c.execute("SET CONSTRAINTS ALL DEFERRED")
        for name, rows in tables:
            if name not in IMPORT_TABLES:
                raise ValueError("Unexpected table")
            cols = await c.fetch("SELECT column_name,udt_name,numeric_scale FROM information_schema.columns WHERE table_schema='public' AND table_name=$1", name)
            types = {r["column_name"]:r["udt_name"] for r in cols}
            scales = {r["column_name"]:r["numeric_scale"] for r in cols if r["udt_name"]=="numeric"}
            if name == "knowledge_chunks":
                sources = {str(r["id"]):r["content_sha256"] for r in await c.fetch("SELECT d.id,e.content_sha256 FROM knowledge_documents d JOIN evidence_records e ON e.id=d.evidence_id")}
                for row in rows: validate_chunk_content(row, sources[row["document_id"]])
            if name == "rerank_result_cache":
                chunks = {str(r["id"]):r["embedding_text_sha256"] for r in await c.fetch("SELECT id,embedding_text_sha256 FROM knowledge_chunks")}
                for row in rows:
                    validate_cache_closure(row, chunks)
                    validate_cache_raw(row)
            groups = defaultdict(list)
            for row in rows:
                production_row(name, row)
                if not set(row) <= types.keys(): raise ValueError("Unknown fields")
                groups[tuple(sorted(row))].append(row)
            inserted = unchanged = 0
            for fields, group in groups.items():
                selected = ",".join('"'+key+'"' for key in fields)
                for start in range(0,len(group),1000):
                    part = group[start:start+1000]
                    stored = {str(r["id"]):r for r in await c.fetch(f'SELECT {selected} FROM "{name}" WHERE id=ANY($1::uuid[])',[UUID(r["id"]) for r in part])}
                    pending=[]
                    for row in part:
                        v={k:typed_value(row[k],types[k]) for k in fields}
                        for k,scale in scales.items():
                            if v.get(k) is not None and scale is not None: v[k]=v[k].quantize(Decimal(1).scaleb(-scale),rounding=ROUND_HALF_UP)
                        values=tuple(v[k] for k in fields); old=stored.get(row["id"])
                        if old is not None:
                            if any(old[k]!=value for k,value in zip(fields,values)): raise ValueError("Existing ID conflict: "+name+"/"+row["id"])
                            unchanged+=1
                        else: pending.append(values)
                    if pending:
                        await c.copy_records_to_table(name,records=pending,columns=fields);inserted+=len(pending)
            counts[name]={"inserted":inserted,"unchanged":unchanged,"input":len(rows)}
            if fail_after_table==name: raise RuntimeError("Injected formal transaction failure")
        await c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        await check_business(c,batch)
    return counts


async def activate(c, batch, validation_report, *, commit=False):
    """Validate and switch PG publication; caller compensates Qdrant separately."""
    report = json.loads(validation_report.read_text(encoding="utf-8"))
    if (not report.get("passed") or not validation_report.resolve().is_relative_to(batch.resolve())
        or report.get("index_id")!=INDEX_ID
        or report.get("import_manifest_sha256")!=sha(batch/'prepared/import-manifest.json')
        or report.get("admission_sha256")!=sha(batch/'prepared/admission.json')):
        raise ValueError("Actual release acceptance report required")
    for dependency in report.get("dependencies", []):
        path=(ROOT/dependency["path"]).resolve()
        if not path.is_relative_to(batch.resolve()) or sha(path)!=dependency["sha256"]:
            raise ValueError("Acceptance dependency identity changed")
    if not report.get("dependencies"):raise ValueError("Readiness dependency reports required")
    await check_business(c,batch)
    await c.execute("SET default_transaction_read_only=off")
    tx=c.transaction();await tx.start()
    try:
        await c.execute("SELECT pg_advisory_xact_lock(63420261029)")
        index=await c.fetchrow("SELECT * FROM index_publications WHERE id=$1 FOR UPDATE",UUID(INDEX_ID))
        if index is None or index["state"] not in ("staging","validated","active"): raise ValueError("Release not ready")
        await c.execute("UPDATE index_publications SET state='retired' WHERE index_kind='knowledge' AND scope='public' AND state='active' AND id<>$1",UUID(INDEX_ID))
        await c.execute("UPDATE policy_versions SET state='retired' WHERE policy_kind='retrieval' AND state='active' AND id<>$1",UUID(POLICY_ID))
        ref=validation_report.relative_to(ROOT).as_posix()
        await c.execute("UPDATE policy_versions SET state='active',activated_at=coalesce(activated_at,now()),approved_by='user-authorized-k6-release',validation_report_ref=$2 WHERE id=$1",UUID(POLICY_ID),ref)
        await c.execute("UPDATE dictionary_releases SET status='published',published_at=coalesce(published_at,now()) WHERE id=$1",UUID(DICTIONARY_ID))
        await c.execute("UPDATE knowledge_documents SET status='published' WHERE id=ANY($1::uuid[])",[UUID(r["id"]) for name,rs in package_rows(batch,batch/'prepared/import-manifest.json') if name=='knowledge_documents' for r in rs])
        await c.execute("UPDATE index_publications SET state='active',activated_at=coalesce(activated_at,now()),validation_report_ref=$2 WHERE id=$1",UUID(INDEX_ID),ref)
        active = await load_active_publication(c)
        reader_summary = {key:value for key,value in active.items() if key != "alias_rows"}
        if commit: await tx.commit()
        else: await tx.rollback()
        return {"commit":commit,"index_id":INDEX_ID,"validation_report_sha256":sha(validation_report),"reader_verified_before_commit":True,"reader_summary":reader_summary}
    except BaseException:
        await tx.rollback();raise


async def load_active_publication(c):
    """Actual read entry: PG pointer authoritative, immutable artifacts fail closed."""
    records=await c.fetch("SELECT * FROM index_publications WHERE index_kind='knowledge' AND scope='public' AND state='active'")
    if len(records)!=1:raise ValueError("No unique active public knowledge release")
    index=dict(records[0])
    dictionary=await c.fetchrow("SELECT * FROM dictionary_releases WHERE status='published' AND manifest_sha256=$1",index['alias_release_sha256'])
    policy=await c.fetchrow("SELECT * FROM policy_versions WHERE policy_kind='retrieval' AND version=$1 AND state='active'",index['rrf_policy_version'])
    if dictionary is None or policy is None:raise ValueError("Active index references missing/revoked dictionary or policy")
    for uri,digest in ((dictionary['manifest_uri'],dictionary['manifest_sha256']),(policy['content_ref'],policy['content_sha256'])):
        p=(ROOT/uri).resolve()
        if not p.is_relative_to(ROOT) or sha(p)!=digest:raise ValueError("Active immutable artifact changed")
    if str(dictionary['id'])!=DICTIONARY_ID or str(policy['id'])!=POLICY_ID:raise ValueError('Active release linked to wrong dictionary or policy')
    validation=(ROOT/index['validation_report_ref']).resolve()
    if not validation.is_relative_to(BATCH.resolve()) or not json.loads(validation.read_text(encoding='utf-8')).get('passed'):raise ValueError('Active publication validation missing')
    plan=json.loads((BATCH/'prepared/index-build-plan.json').read_text(encoding='utf-8'))
    sparse=(ROOT/index['sparse_artifact_key']).resolve()
    if not sparse.is_relative_to(ROOT) or sha(sparse)!=plan['bm25']['sha256']:raise ValueError("Active BM25 identity differs")
    if (index['embedding_model']!='qwen3.7-text-embedding' or index['embedding_dimension']!=1024
        or index['vector_collection']!=plan['proposed_vector_collection'] or str(index['id'])!=plan['index_id']):
        raise ValueError("Active vector release differs from accepted identity")
    snapshot=json.loads((ROOT/dictionary['manifest_uri']).read_text(encoding='utf-8'))
    if snapshot['id']!=str(dictionary['id']):raise ValueError("Dictionary identity mismatch")
    # Review/status changes invalidate live admission without editing historical files.
    grouped=defaultdict(list)
    for entry in snapshot['entries']:grouped[entry['table']].append(entry)
    alias_counts={}
    alias_rows={}
    for table,entries in grouped.items():
        if table not in ('manufacturer_aliases','product_aliases','search_terminology'):raise ValueError('Invalid dictionary table')
        records=await c.fetch('SELECT * FROM "'+table+'" WHERE id=ANY($1::uuid[])',[UUID(e['id']) for e in entries])
        if len(records)!=len(entries) or any(r['status']!='approved' for r in records):raise ValueError('Dictionary contains withdrawn/unapproved names')
        actual={str(r['id']):r for r in records}
        for entry in entries:
            stored=actual[entry['id']]
            projected={k:(str(stored[k]) if isinstance(stored[k],UUID) else stored[k].isoformat() if isinstance(stored[k],datetime) else stored[k]) for k in entry['fields']}
            digest=hashlib.sha256(json.dumps(projected,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            if digest!=entry['row_sha256']:raise ValueError('Approved dictionary row content changed')
        alias_counts[table]=len(records)
        names=('id','manufacturer_id','product_id','concept_id','alias','alias_key','alias_text','normalized_alias','term_text','normalized_term','scope_key','language_tag','alias_kind','concept_kind')
        alias_rows[table]=[{k:str(r[k]) if isinstance(r[k],UUID) else r[k] for k in names if k in r} for r in records]
    invalid=await c.fetchval("SELECT count(*) FROM knowledge_chunks c JOIN knowledge_documents d ON d.id=c.document_id JOIN evidence_records e ON e.id=d.evidence_id WHERE c.eligible_for_online AND (d.status<>'published' OR e.status<>'verified' OR e.visibility<>'public')")
    if invalid:raise ValueError("Active knowledge has withdrawn or invalid evidence")
    return {'index_id':str(index['id']),'vector_collection':index['vector_collection'],'sparse_artifact_key':index['sparse_artifact_key'],'dictionary_id':str(dictionary['id']),'dictionary_manifest_uri':dictionary['manifest_uri'],'dictionary_manifest_sha256':dictionary['manifest_sha256'],'policy_id':str(policy['id']),'policy_version':policy['version'],'embedding_model':index['embedding_model'],'embedding_dimension':index['embedding_dimension'],'alias_counts':alias_counts,'alias_rows':alias_rows,'scope':'public_source_scoped_explanation_only','query_directions':['en->en','zh-Hans->en']}
