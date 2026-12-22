"""Apply explicitly approved source links without changing immutable OpenDB facts."""

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re

import sqlalchemy as sa

from app.infrastructure.db import schema as db
from app.infrastructure.ingestion.normalization import MAPPING_VERSION, normalize_record


def load_corrections(snapshot):
    path = snapshot.manifest_path.parents[2] / "data/overrides/opendb-corrections.json"
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("version") != 1 or not isinstance(config.get("corrections"), list):
        raise ValueError("Unsupported OpenDB corrections configuration")
    records = {f"{r.category}/{r.source_id}": r for r in snapshot.records}
    result = {}
    for entry in config["corrections"]:
        source_key, target_key = entry["source_key"], entry["target_key"]
        if source_key in result or not source_key.startswith("PSU/") or not target_key.startswith("Storage/"):
            raise ValueError("Correction must uniquely link a PSU source to an existing Storage source")
        if source_key not in records or target_key not in records:
            raise ValueError("Correction source or target is absent from the snapshot")
        approval = entry.get("approval", {})
        if approval.get("user_authorized") is not True or not isinstance(approval.get("reason"), str) or not approval["reason"].strip():
            raise ValueError("Correction requires explicit user approval and a reason")
        source, target = records[source_key], records[target_key]
        for label, record in (("source", source), ("target", target)):
            expected = entry.get(f"expected_{label}_sha256")
            if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected) or record.sha256 != expected:
                raise ValueError(f"Correction {label} fingerprint differs")
        evidence = entry["evidence"]
        if evidence.get("storage_type") != "SSD" or evidence.get("capacity_gb") != 4000 or evidence.get("form_factor") != "M.2-2280" or evidence.get("heatsink") is not True:
            raise ValueError("Correction requires the approved 4TB M.2-2280 heatsink SSD evidence")
        for record in (source, target):
            metadata = record.raw.get("metadata", {})
            if metadata.get("manufacturer") != evidence.get("manufacturer") or not evidence.get("manufacturer"):
                raise ValueError("Correction manufacturer does not match")
            if not evidence.get("mpn") or evidence["mpn"] not in metadata.get("part_numbers", []):
                raise ValueError("Correction MPN does not match both records")
            title = metadata.get("name", "")
            if not re.search(r"\bSSD\b", title, re.I) or not re.search(r"heatsink", title, re.I):
                raise ValueError("Correction SSD/heatsink identity is not explicit")
        if not re.search(r"\b4\s*TB\b", source.raw["metadata"]["name"], re.I):
            raise ValueError("Correction source capacity is not explicit")
        mapped = normalize_record("Storage", target.raw, schema=snapshot.schemas["Storage"])
        if mapped["quarantined"] or any(mapped["spec"].get(k) != evidence[k] for k in ("storage_type", "capacity_gb", "form_factor")):
            raise ValueError("Correction target SSD specifications do not match")
        original = normalize_record("PSU", source.raw, schema=snapshot.schemas["PSU"])
        if not original["quarantined"] or not any(i["code"] == "category_mismatch" for i in original["issues"]):
            raise ValueError("Correction source is not the expected category mismatch")
        result[source_key] = entry
    return result


def _same_value(column, actual, expected):
    if actual is not None and expected is not None and isinstance(column.type, sa.Numeric):
        expected = Decimal(str(expected)).quantize(Decimal(1).scaleb(-column.type.scale), rounding=ROUND_HALF_UP)
    return actual == expected


def correction_issue(entry):
    return dict(field="product.category", code="approved_category_correction", severity="info",
                message="已批准将错放的 SSD 来源关联到已核实的同款 Storage 商品，不新增重复商品",
                resolved=True, **deepcopy(entry))


def correction_issues(original_issues, entry):
    issues = deepcopy(original_issues)
    for item in issues:
        if item.get("code") == "category_mismatch":
            item.update(resolved=True, resolution="approved_category_correction")
    return [*issues, correction_issue(entry)]


def _verify_raw(row, record):
    if row["record_sha256"] != record.sha256 or row["raw_jsonb"] != record.raw or row["source_path"] != record.path:
        raise ValueError("Stored correction source differs from immutable snapshot")


async def apply_corrections(engine, snapshot, report_dir: Path):
    entries = load_corrections(snapshot)
    report_dir = Path(report_dir)
    if report_dir.exists() and any(report_dir.iterdir()):
        raise FileExistsError("Use a fresh correction report directory")
    records = {f"{r.category}/{r.source_id}": r for r in snapshot.records}
    audits = []
    async with engine.begin() as connection:
        await connection.execute(sa.text("SELECT pg_advisory_xact_lock(167924, 2)"))
        batch = (await connection.execute(sa.select(db.source_imports).where(
            db.source_imports.c.source_name == "opendb",
            db.source_imports.c.snapshot_sha256 == snapshot.manifest["content_sha256"],
            db.source_imports.c.mapping_version == MAPPING_VERSION,
        ))).mappings().one_or_none()
        if entries and (not batch or batch["status"] != "imported" or batch["schema_sha256"] != snapshot.schema_sha256):
            raise ValueError("Correction requires the completed matching source import")
        for source_key, entry in entries.items():
            source, target = records[source_key], records[entry["target_key"]]
            rows = (await connection.execute(sa.select(db.source_records).where(
                db.source_records.c.import_id == batch["id"],
                sa.or_(sa.and_(db.source_records.c.category == source.category, db.source_records.c.source_record_id == source.source_id),
                       sa.and_(db.source_records.c.category == target.category, db.source_records.c.source_record_id == target.source_id)),
            ))).mappings().all()
            by_key = {f"{r['category']}/{r['source_record_id']}": r for r in rows}
            if set(by_key) != {source_key, entry["target_key"]}:
                raise ValueError("Correction source records are missing")
            old, target_row = by_key[source_key], by_key[entry["target_key"]]
            _verify_raw(old, source)
            _verify_raw(target_row, target)
            product_id = target_row["product_id"]
            product = (await connection.execute(sa.select(db.products).where(db.products.c.id == product_id))).mappings().one_or_none()
            spec = (await connection.execute(sa.select(db.storage_specs).where(db.storage_specs.c.product_id == product_id))).mappings().one_or_none()
            mapped = normalize_record("Storage", target.raw, schema=snapshot.schemas["Storage"])
            if not product or product["category"] != "Storage" or not spec or target_row["validation_status"] == "quarantined":
                raise ValueError("Correction target must be an existing Storage product")
            if any(product[k] != v for k, v in mapped["product"].items()):
                raise ValueError("Correction target product facts have drifted")
            manufacturer = (await connection.execute(sa.select(db.manufacturers.c.name).where(db.manufacturers.c.id == product["manufacturer_id"]))).scalar_one_or_none()
            if manufacturer != entry["evidence"]["manufacturer"]:
                raise ValueError("Correction target manufacturer has drifted")
            if any(not _same_value(db.storage_specs.c[k], spec[k], v) for k, v in mapped["spec"].items()):
                raise ValueError("Correction target Storage specifications have drifted")
            mpn = (await connection.execute(sa.select(db.product_identifiers.c.id).where(
                db.product_identifiers.c.product_id == product_id, db.product_identifiers.c.scheme == "mpn",
                db.product_identifiers.c.value == entry["evidence"]["mpn"],
            ))).first()
            canonical_id = (await connection.execute(sa.select(db.product_identifiers.c.product_id).where(
                db.product_identifiers.c.scheme == "opendb", db.product_identifiers.c.value == entry["target_key"],
            ))).scalar_one_or_none()
            if not mpn or canonical_id != product_id:
                raise ValueError("Correction target product identifiers do not match")
            marker = correction_issue(entry)
            existing_markers = [i for i in old["validation_errors"] if i.get("code") == "approved_category_correction"]
            reused = old["product_id"] is not None
            if reused:
                if old["product_id"] != product_id or existing_markers != [marker] or old["validation_status"] != "invalid":
                    raise ValueError("Stored correction differs from approved mapping")
            elif old["validation_status"] != "quarantined" or existing_markers:
                raise ValueError("Correction source is no longer an untouched quarantined record")
            category_issues = [i for i in old["validation_errors"] if i.get("code") == "category_mismatch"]
            if len(category_issues) != 1 or (reused and category_issues[0].get("resolved") is not True):
                raise ValueError("Expected original category error is absent or unresolved")
            source_rows = (await connection.execute(sa.select(db.source_records.c.product_id).where(
                db.source_records.c.import_id == batch["id"], db.source_records.c.category == source.category,
            ))).all()
            counts = deepcopy(batch["counts"])
            source_counts = counts[source.category]
            source_counts_before = deepcopy(source_counts)
            mapped_count = sum(r.product_id is not None for r in source_rows)
            if source_counts["imported_products"] != mapped_count or source_counts["quarantined_records"] != len(source_rows) - mapped_count:
                raise ValueError("Source-category batch statistics have drifted")
            before = dict(old)
            for scheme, value in (("opendb", source_key), ("opendb_uuid", source.source_id)):
                identifiers = (await connection.execute(sa.select(db.product_identifiers).where(
                    db.product_identifiers.c.scheme == scheme, db.product_identifiers.c.value == value,
                    db.product_identifiers.c.region == "all",
                ))).mappings().all()
                matching = [r for r in identifiers if r["product_id"] == product_id]
                if scheme == "opendb" and any(r["product_id"] != product_id for r in identifiers):
                    raise ValueError("Corrected qualified source identity belongs to another product")
                if not matching:
                    if reused:
                        raise ValueError("Stored correction identifier is missing")
                    await connection.execute(db.product_identifiers.insert().values(
                        product_id=product_id, scheme=scheme, value=value, region="all", source="opendb",
                    ))
            if not reused:
                issues = correction_issues(old["validation_errors"], entry)
                await connection.execute(db.source_records.update().where(db.source_records.c.id == old["id"]).values(
                    product_id=product_id, validation_status="invalid", validation_errors=issues,
                ))
                source_counts["imported_products"] += 1
                source_counts["quarantined_records"] -= 1
                source_counts["basic_ready_records"] += bool(mapped["basic_ready"])
                await connection.execute(db.source_imports.update().where(db.source_imports.c.id == batch["id"]).values(counts=counts))
                batch = {**batch, "counts": counts}
            after = dict((await connection.execute(sa.select(db.source_records).where(db.source_records.c.id == old["id"]))).mappings().one())
            audits.append(dict(source_key=source_key, target_key=entry["target_key"], product_id=str(product_id),
                               reused=reused, before=before, after=after, source_counts_before=source_counts_before,
                               source_counts_after=deepcopy(counts[source.category])))
    summary = dict(status="complete", completed_at_utc=datetime.now(timezone.utc).isoformat(),
                   snapshot_sha256=snapshot.manifest["content_sha256"], corrections=len(audits),
                   applied=sum(not a["reused"] for a in audits), reused=sum(a["reused"] for a in audits),
                   products_created=0, source_category_statistics=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (report_dir / "audit.jsonl").write_text("".join(json.dumps(a, ensure_ascii=False, default=str) + "\n" for a in audits), encoding="utf-8")
    return summary
