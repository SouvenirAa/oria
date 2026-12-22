"""Verify immutable local inputs and import the nine PC categories transactionally."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import unicodedata
from uuid import UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from app.infrastructure.db import schema as db
from app.infrastructure.ingestion.corrections import correction_issue, correction_issues, load_corrections
from app.infrastructure.ingestion.normalization import BASIC_FIELDS, MAPPING_VERSION, normalize_record


PRODUCT_NAMESPACE = UUID("b3c8079b-a22e-58f0-a68d-a5da8227a67b")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def nested_null_count(value):
    if isinstance(value, dict):
        return sum(1 if child is None else nested_null_count(child) for child in value.values())
    if isinstance(value, list):
        return sum(1 if child is None else nested_null_count(child) for child in value)
    return 0


def same_spec_value(column, actual, expected):
    if actual is not None and expected is not None and isinstance(column.type, sa.Numeric):
        expected = Decimal(str(expected)).quantize(Decimal(1).scaleb(-column.type.scale), rounding=ROUND_HALF_UP)
    return actual == expected


@dataclass(frozen=True)
class SourceRecord:
    category: str
    source_id: str
    path: str
    sha256: str
    raw: object
    parse_error: str | None = None


@dataclass(frozen=True)
class Snapshot:
    root: Path
    manifest: dict
    schemas: dict
    records: list[SourceRecord]
    schema_sha256: str
    manifest_path: Path


def child_path(root, relative):
    relative = PurePosixPath(relative)
    if relative.is_absolute() or ".." in relative.parts or "\\" in str(relative) or ":" in str(relative):
        raise ValueError(f"Invalid snapshot-relative path: {relative}")
    target = root.joinpath(*relative.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Snapshot path escapes its root: {relative}")
    current = target
    while current != root:
        if current.is_symlink():
            raise ValueError(f"Snapshot contains a symlink: {relative}")
        current = current.parent
    return target


def reject_constant(value):
    raise ValueError(f"Non-JSON numeric constant: {value}")


def verify_snapshot(project_root: Path, manifest_path: Path) -> Snapshot:
    project_root = project_root.resolve()
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_relative_to(project_root):
        raise ValueError("Manifest must be within the project root")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "complete" or manifest.get("manifest_version") != 1:
        raise ValueError("Snapshot is not complete or uses an unsupported manifest")
    if set(manifest.get("diy_categories", [])) != set(db.HARDWARE_CATEGORIES):
        raise ValueError("Snapshot must declare exactly the nine PC categories")
    root = child_path(project_root, manifest["snapshot_path"])
    index_path = child_path(project_root, manifest["file_manifest_path"])
    if index_path != root / "snapshot-files.json":
        raise ValueError("File inventory is not the snapshot's inventory")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    files = index["files"]
    if files != sorted(files, key=lambda entry: entry["path"]) or len({f["path"] for f in files}) != len(files):
        raise ValueError("File inventory must have unique, sorted paths")
    checksum = digest(encoded(files).encode("utf-8"))
    if checksum != manifest["content_sha256"] or checksum != index.get("content_sha256"):
        raise ValueError("Snapshot inventory hash mismatch")
    for key in ("status", "file_count", "total_bytes", "record_counts", "diy_record_count"):
        if index.get(key) != manifest.get(key):
            raise ValueError(f"Snapshot summary mismatch: {key}")
    if len(files) != manifest["file_count"] or sum(f["bytes"] for f in files) != manifest["total_bytes"]:
        raise ValueError("Snapshot file count or byte total mismatch")
    if index.get("source", {}).get("head") != manifest.get("source_head"):
        raise ValueError("Snapshot source version mismatch")
    expected = {entry["path"] for entry in files}
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p != index_path}
    if actual != expected:
        raise ValueError("Snapshot has missing or unlisted files")
    required = {"LICENSE.txt", "NOTICE.md"} | {f"schemas/{cat}.schema.json" for cat in db.HARDWARE_CATEGORIES}
    if not required.issubset(expected):
        raise ValueError("Snapshot is missing schemas or licensing files")
    records, schemas, schema_files, counts = [], {}, [], Counter()
    for entry in files:
        name = entry["path"]
        data = child_path(root, name).read_bytes()
        if len(data) != entry["bytes"] or digest(data) != entry["sha256"]:
            raise ValueError(f"Snapshot file content mismatch: {name}")
        path = PurePosixPath(name)
        if len(path.parts) == 3 and path.parts[0] == "open-db" and path.suffix == ".json":
            counts[path.parts[1]] += 1
            if path.parts[1] in db.HARDWARE_CATEGORIES:
                error = None
                try:
                    raw = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
                except (ValueError, UnicodeError) as exc:
                    raw = {"unparsed_text": data.decode("utf-8", errors="replace")}
                    error = str(exc)
                records.append(SourceRecord(path.parts[1], path.stem, name, entry["sha256"], raw, error))
        if name in {f"schemas/{cat}.schema.json" for cat in db.HARDWARE_CATEGORIES}:
            schemas[path.name.removesuffix(".schema.json")] = json.loads(data)
            schema_files.append(entry)
    if dict(sorted(counts.items())) != manifest["record_counts"]:
        raise ValueError("Snapshot category counts mismatch")
    if len(records) != manifest["diy_record_count"] or any(not counts[cat] for cat in db.HARDWARE_CATEGORIES):
        raise ValueError("Snapshot PC record counts mismatch")
    return Snapshot(root, manifest, schemas, records, digest(encoded(schema_files).encode("utf-8")), manifest_path)


def issue(field, code, message, raw_value=None, severity="warning"):
    return dict(field=field, code=code, message=message, raw_value=raw_value, severity=severity)


def manufacturer_key(name):
    if not isinstance(name, str):
        return None
    name = " ".join(unicodedata.normalize("NFKC", name).split())
    if not name or name.casefold() in {"none", "null", "unknown", "n/a"}:
        return None
    return name.casefold()


async def resolve_manufacturers(connection, names):
    canonical = (await connection.execute(sa.select(db.manufacturers))).mappings().all()
    aliases = (await connection.execute(sa.select(db.manufacturer_aliases))).mappings().all()
    keys = {}
    for row in canonical:
        keys.setdefault(row["name_key"], set()).add(row["id"])
    for row in aliases:
        keys.setdefault(row["alias_key"], set()).add(row["manufacturer_id"])
    resolved, new_manufacturers, new_aliases = {}, [], []
    for name in sorted({n for n in names if isinstance(n, str)}):
        key = manufacturer_key(name)
        if key is None:
            resolved[name] = None
            continue
        candidates = keys.get(key, set())
        if len(candidates) > 1:
            resolved[name] = None
            continue
        manufacturer_id = next(iter(candidates)) if candidates else uuid5(PRODUCT_NAMESPACE, "manufacturer/" + key)
        if not candidates:
            new_manufacturers.append(dict(id=manufacturer_id, name=" ".join(unicodedata.normalize("NFKC", name).split()), name_key=key))
            keys[key] = {manufacturer_id}
        if not any(a["alias_key"] == key for a in aliases) and not any(a["alias_key"] == key for a in new_aliases):
            new_aliases.append(dict(manufacturer_id=manufacturer_id, alias=name, alias_key=key))
        resolved[name] = manufacturer_id
    if new_manufacturers:
        await connection.execute(db.manufacturers.insert(), new_manufacturers)
    if new_aliases:
        await connection.execute(db.manufacturer_aliases.insert(), new_aliases)
    return resolved, {key for key, ids in keys.items() if len(ids) > 1}


async def insert_chunks(connection, table, values, size=200):
    for start in range(0, len(values), size):
        await connection.execute(table.insert(), values[start:start + size])


def write_reports(directory, summary, records, completeness):
    directory.mkdir(parents=True, exist_ok=True)
    lines = ["Oria D2 数据质量报告", f"来源版本：{summary['source_version']}",
        f"映射版本：{summary['mapping_version']}", f"输入/原始记录：{summary['input_records']}",
        f"规范产品（去重）：{summary['imported_products']}", f"已关联来源：{summary['mapped_source_records']}",
        f"隔离原文：{summary['quarantined_records']}",
        f"基础字段检查通过（产品去重）：{summary['basic_ready_products']}", f"重复导入复用：{summary['reused']}", "",
        "来源类别 | 输入来源 | 已关联来源 | 隔离原文 | 基础检查通过来源"]
    lines.extend(f"{cat} | {s['input_records']} | {s['imported_products']} | {s['quarantined_records']} | {s['basic_ready_records']}" for cat, s in summary["per_category"].items())
    lines.extend(["", "缺字段的产品仍保留；隔离项也完整写入 source_records，不自动改类别。",
        "经用户批准且双侧哈希与精确型号核实的纠错可关联已有商品；来源类别保留，产品类别独立统计。",
        "来源类别计数不是该类别规范产品数；多条来源可关联同一商品，规范字段完整度按产品去重。",
        "records.jsonl：每条输入的来源、产品关联、逐字段原因和基础检查结果。",
        "issues.jsonl：每个字段问题一行，可按 category/source_id/field/code 筛选。",
        "field-completeness.json：按规范产品统计列NULL，not_applicable单列；nested_unknown_values统计容器内未知值。",
        "known仅表示列非NULL，不代表容器内部完整、已核实兼容或已经可以推荐。",
        "NULL 不等于否定值，false 与有效计数零保留。未创建任何报价、商品图或性能分数。",
        "基础检查只是所列字段门槛，不是完整度百分比或最终可推荐资格。",
        "未知占位字符串如 connector='None' 不算有效参数，记录仍保留；基础通过数以本报告为准。",
        "OpenDB 身份按 category/UUID 区分；同名或共享 MPN 不自动合并。"])
    payloads = {
        "summary.json": json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        "records.jsonl": "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records),
        "issues.jsonl": "".join(json.dumps({"category": row["category"], "source_id": row["source_id"], "product_id": row["product_id"], **item}, ensure_ascii=False) + "\n" for row in records for item in row["issues"]),
        "field-completeness.json": json.dumps(completeness, ensure_ascii=False, indent=2) + "\n",
        "quality-report.txt": "\n".join(lines) + "\n",
    }
    for name in payloads:
        if (directory / name).exists():
            raise FileExistsError(f"Report already exists: {directory / name}")
    for name, text in payloads.items():
        target = directory / name
        temporary = directory / (name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(target)


async def import_snapshot(engine: AsyncEngine, snapshot: Snapshot, report_dir: Path) -> dict:
    if any((report_dir / name).exists() for name in ("summary.json", "records.jsonl", "issues.jsonl", "field-completeness.json", "quality-report.txt")):
        raise FileExistsError("Use a fresh report directory to preserve previous results")
    started = datetime.now(timezone.utc).isoformat()
    corrections = load_corrections(snapshot)
    records_by_key = {f"{r.category}/{r.source_id}": r for r in snapshot.records}
    normalized = [normalize_record(r.category, r.raw, schema=snapshot.schemas[r.category]) for r in snapshot.records]
    for index, record in enumerate(snapshot.records):
        entry = corrections.get(f"{record.category}/{record.source_id}")
        if entry:
            original = normalized[index]
            target = records_by_key[entry["target_key"]]
            mapped = normalize_record(target.category, target.raw, schema=snapshot.schemas[target.category])
            mapped["issues"] = correction_issues(original["issues"], entry)
            mapped["schema_valid"] = original["schema_valid"]
            normalized[index] = mapped
    qualified_ids = [(r.category, r.source_id) for r in snapshot.records]
    if len(set(qualified_ids)) != len(qualified_ids):
        raise ValueError("Duplicate category/source identity")
    shared_ids = {key for key, count in Counter(r.source_id for r in snapshot.records).items() if count > 1}
    for record, mapped in zip(snapshot.records, normalized, strict=True):
        if record.source_id in shared_ids:
            mapped["issues"].append(issue("opendb_id", "uuid_shared_across_categories", "源 UUID 被不同类别复用，使用类别限定来源键", record.source_id))
        raw_id = record.raw.get("opendb_id") if isinstance(record.raw, dict) else None
        if record.parse_error or raw_id != record.source_id or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", record.source_id):
            mapped["quarantined"] = True
            mapped["issues"].append(issue("opendb_id", "source_identity_invalid", record.parse_error or "文件来源 ID 与原始 UUID 不一致或格式无效", raw_id, "error"))
    reports, per_category, completeness = [], {}, {}
    for category in db.HARDWARE_CATEGORIES:
        per_category[category] = dict(input_records=0, imported_products=0, quarantined_records=0, basic_ready_records=0, schema_valid_records=0, records_with_issues=0)
        completeness[category] = {c.name: dict(known=0, missing=0, not_applicable=0, nested_unknown_values=0, records_with_nested_unknown=0) for c in db.SPEC_TABLES[category].columns if c.name not in {"product_id", "category", "extra_specs", "chipset_manufacturer_id"}}
    async with engine.begin() as connection:
        # All imports share this lock: identity and manufacturer registration are one transaction.
        await connection.execute(sa.text("SELECT pg_advisory_xact_lock(167924, 2)"))
        existing_batch = (await connection.execute(sa.select(db.source_imports).where(
            db.source_imports.c.source_name == "opendb",
            db.source_imports.c.snapshot_sha256 == snapshot.manifest["content_sha256"],
            db.source_imports.c.mapping_version == MAPPING_VERSION,
        ))).mappings().one_or_none()
        existing_sources = {}
        if existing_batch:
            if existing_batch["status"] != "imported":
                raise ValueError("Existing batch is not a completed import")
            if existing_batch["schema_sha256"] != snapshot.schema_sha256:
                raise ValueError("Existing batch schema fingerprint differs")
            rows = (await connection.execute(sa.select(db.source_records).where(db.source_records.c.import_id == existing_batch["id"]))).mappings().all()
            existing_sources = {(r["category"], r["source_record_id"]): r for r in rows}
            if set(existing_sources) != set(qualified_ids):
                raise ValueError("Existing imported batch has missing or extra records")
            import_id, reused = existing_batch["id"], True
        else:
            import_id = (await connection.execute(db.source_imports.insert().values(
                source_name="opendb", source_version=snapshot.manifest["source_head"],
                snapshot_path=snapshot.manifest["snapshot_path"], snapshot_sha256=snapshot.manifest["content_sha256"],
                schema_sha256=snapshot.schema_sha256, mapping_version=MAPPING_VERSION,
            ).returning(db.source_imports.c.id))).scalar_one()
            reused = False
        names = [m[key] for m in normalized if not m["quarantined"] for key in ("manufacturer_name", "chipset_manufacturer_name")]
        if reused:
            manufacturer_ids, conflicting_names = {}, set()
        else:
            manufacturer_ids, conflicting_names = await resolve_manufacturers(connection, names)
        previous_products = (await connection.execute(sa.select(db.product_identifiers.c.value, db.product_identifiers.c.product_id).where(db.product_identifiers.c.scheme == "opendb"))).all()
        existing_products = dict(previous_products)
        products, identifiers, sources = [], [], []
        product_categories, basic_ready_ids, seen_identifiers = {}, set(), set()
        specs = {category: [] for category in db.HARDWARE_CATEGORIES}
        for record, mapped in zip(snapshot.records, normalized, strict=True):
            category, source_key = record.category, f"{record.category}/{record.source_id}"
            correction = corrections.get(source_key)
            canonical_key = correction["target_key"] if correction else source_key
            product_category = records_by_key[canonical_key].category
            old = existing_sources.get((category, record.source_id))
            if old:
                if old["record_sha256"] != record.sha256 or old["raw_jsonb"] != record.raw or old["source_path"] != record.path:
                    raise ValueError(f"Stored source differs from snapshot: {source_key}")
                product_id, status = old["product_id"], old["validation_status"]
                issues = old["validation_errors"]
                if (product_id is None) != mapped["quarantined"]:
                    raise ValueError(f"Stored mapping is incomplete: {source_key}")
                if product_id is not None and product_id != uuid5(PRODUCT_NAMESPACE, "opendb/" + canonical_key):
                    raise ValueError(f"Stored product identity differs: {source_key}")
                if correction and ([i for i in issues if i.get("code") == "approved_category_correction"] != [correction_issue(correction)] or status != "invalid"):
                    raise ValueError(f"Stored correction differs from approved mapping: {source_key}")
            else:
                issues = mapped["issues"]
                product_id = None if mapped["quarantined"] else uuid5(PRODUCT_NAMESPACE, "opendb/" + canonical_key)
                status = "quarantined" if mapped["quarantined"] else "valid" if not correction and mapped["schema_valid"] and not any(i.get("severity") == "error" for i in issues) else "invalid"
            if product_id is not None:
                specification = {**mapped["spec"], "product_id": product_id}
                if mapped["basic_ready"]:
                    basic_ready_ids.add(product_id)
                if product_id not in product_categories:
                    product_categories[product_id] = product_category
                    specs[product_category].append(specification)
                    # Completeness belongs to unique products, not duplicate source records.
                    canonical_issues = normalize_record(product_category, records_by_key[canonical_key].raw)["issues"] if correction else issues
                    for column in completeness[product_category]:
                        completeness[product_category][column]["missing" if specification.get(column) is None else "known"] += 1
                        nested = nested_null_count(specification.get(column))
                        completeness[product_category][column]["nested_unknown_values"] += nested
                        completeness[product_category][column]["records_with_nested_unknown"] += bool(nested)
                        if specification.get(column) is None and any(i["field"] == column and i["code"] == "not_applicable" for i in canonical_issues):
                            completeness[product_category][column]["not_applicable"] += 1
                    if not reused:
                        if canonical_key in existing_products or source_key in existing_products:
                            raise ValueError(f"Product already exists in another batch; explicit revision is required: {source_key}")
                        product = {**mapped["product"], "id": product_id, "category": product_category, "manufacturer_id": manufacturer_ids.get(mapped["manufacturer_name"])}
                        if product_category == "GPU":
                            specification["chipset_manufacturer_id"] = manufacturer_ids.get(mapped["chipset_manufacturer_name"])
                        for key, column in (("manufacturer_name", "manufacturer_id"), ("chipset_manufacturer_name", "chipset_manufacturer_id")):
                            name = mapped[key]
                            if manufacturer_key(name) in conflicting_names:
                                issues.append(issue(column, "manufacturer_identity_conflict", "规范名与已确认别名指向不同厂商，外键保留空值待核实", name, "error"))
                                status = "invalid"
                        products.append(product)
                if not reused:
                    identities = [dict(scheme="opendb", value=source_key, region="all", source="opendb"), dict(scheme="opendb_uuid", value=record.source_id, region="all", source="opendb"), *mapped["identifiers"]]
                    for identifier in identities:
                        identity = (product_id, identifier["scheme"], identifier["value"], identifier.get("region", "all"))
                        if identity not in seen_identifiers:
                            seen_identifiers.add(identity)
                            identifiers.append({**identifier, "region": identity[3], "source": identifier.get("source") or "opendb", "product_id": product_id})
            if not reused:
                sources.append(dict(import_id=import_id, source_record_id=record.source_id, category=category, source_path=record.path, record_sha256=record.sha256, raw_jsonb=record.raw, product_id=product_id, validation_status=status, validation_errors=issues))
            stats = per_category[category]
            stats["input_records"] += 1
            stats["imported_products"] += product_id is not None
            stats["quarantined_records"] += product_id is None
            stats["basic_ready_records"] += bool(mapped["basic_ready"])
            stats["schema_valid_records"] += bool(mapped["schema_valid"])
            stats["records_with_issues"] += bool(issues)
            reports.append(dict(category=category, source_id=record.source_id, product_name=record.raw.get("metadata", {}).get("name") if isinstance(record.raw, dict) and isinstance(record.raw.get("metadata"), dict) else None,
                source_path=record.path, source_sha256=record.sha256, product_id=str(product_id) if product_id else None,
                product_category=product_category if product_id else None, effective_source_key=canonical_key,
                validation_status=status, schema_valid=mapped["schema_valid"], basic_ready=mapped["basic_ready"],
                basic_missing_fields=[f for f in BASIC_FIELDS[product_category] if mapped["spec"] is None or mapped["spec"].get(f) is None], issues=issues))
        if not reused:
            await insert_chunks(connection, db.products, products)
            for category, values in specs.items():
                await insert_chunks(connection, db.SPEC_TABLES[category], values)
            await insert_chunks(connection, db.product_identifiers, identifiers)
            await insert_chunks(connection, db.source_records, sources)
            await connection.execute(db.source_imports.update().where(db.source_imports.c.id == import_id).values(status="imported", counts=per_category))
        else:
            for category in db.HARDWARE_CATEGORIES:
                table = db.SPEC_TABLES[category]
                expected_ids = {row["product_id"] for row in specs[category]}
                if expected_ids:
                    actual_rows = (await connection.execute(sa.select(table).where(table.c.product_id.in_(expected_ids)))).mappings().all()
                    actual = {row["product_id"]: row for row in actual_rows}
                    if set(actual) != expected_ids:
                        raise ValueError(f"Missing category specification rows: {category}")
                    for expected in specs[category]:
                        for field, value in expected.items():
                            if not same_spec_value(table.c[field], actual[expected["product_id"]][field], value):
                                raise ValueError(f"Stored specification differs from snapshot mapping: {category}/{expected['product_id']}/{field}")
    summary = dict(phase="D2", status="complete", import_id=str(import_id), reused=reused, mapping_version=MAPPING_VERSION,
        started_at_utc=started, completed_at_utc=datetime.now(timezone.utc).isoformat(),
        snapshot_sha256=snapshot.manifest["content_sha256"], source_version=snapshot.manifest["source_head"], schema_sha256=snapshot.schema_sha256,
        input_records=len(snapshot.records), imported_products=len(product_categories),
        mapped_source_records=sum(s["imported_products"] for s in per_category.values()),
        products_per_category=dict(Counter(product_categories.values())), approved_corrections=len(corrections),
        quarantined_records=sum(s["quarantined_records"] for s in per_category.values()),
        basic_ready_products=len(basic_ready_ids),
        basic_ready_records=sum(s["basic_ready_records"] for s in per_category.values()),
        per_category_count_basis="source category; imported_products counts mapped sources, not distinct products",
        per_category=per_category, issue_counts=dict(Counter(i["code"] for row in reports for i in row["issues"])),
        scope="Local specifications only; no quotes, images, benchmark scores, or recommendation eligibility are created.")
    write_reports(report_dir, summary, reports, completeness)
    return summary
