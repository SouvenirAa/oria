"""Import collected directory reference prices and shared images without changing specifications."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.infrastructure.db import schema as db
from app.infrastructure.ingestion.opendb import child_path, reject_constant


NAMESPACE = UUID("14a22b25-b89c-464b-9e0b-c2d91e7b0ed3")


def read_jsonl(path: Path):
    rows = []
    for number, line in enumerate(path.read_text("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line, parse_constant=reject_constant)
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{number}: expected an object")
        rows.append(row)
    return rows


def nonempty(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    return value.strip()


def captured_at(row):
    value = datetime.fromisoformat(nonempty(row, "captured_at").replace("Z", "+00:00"))
    if value.utcoffset() is None:
        raise ValueError("captured_at must include a timezone")
    return value.astimezone(timezone.utc)


def object_field(row, key):
    value = row.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be an object")
    return value


def positive_integer(value, field):
    if type(value) is not int or not 0 < value <= 9_223_372_036_854_775_807:
        raise ValueError(f"{field} must be a positive integer")
    return value


def normalize_price(row):
    amount = row.get("reference_price_minor", row.get("price_minor_units"))
    if amount is None:
        return None
    identity = {}
    if row.get("product_id"):
        identity["product_id"] = UUID(row["product_id"])
    else:
        key = row.get("opendb_key")
        if key is None:
            key = f"{nonempty(row, 'category')}/{nonempty(row, 'opendb_id')}"
        category, source_id = key.split("/", 1)
        if category not in db.HARDWARE_CATEGORIES:
            raise ValueError("unsupported OpenDB category")
        identity["opendb_key"] = f"{category}/{UUID(source_id)}"
    currency = row.get("currency", "CNY")
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError("currency must be three uppercase letters")
    evidence = dict(object_field(row, "evidence"))
    match_kind = nonempty(row, "match_kind") if "match_kind" in row else "reference_candidate"
    if match_kind == "synthetic_estimate":
        if row.get("source_url") is not None:
            raise ValueError("synthetic_estimate must not claim a product source_url")
        source_url = None
        if not isinstance(evidence.get("price_basis"), dict) or "seed" not in evidence or "algorithm" not in evidence:
            raise ValueError("synthetic_estimate needs price_basis, seed and algorithm evidence")
    else:
        source_url = nonempty(row, "source_url")
    # 兼容已经冻结的 19 条采纳记录，保留日期、人工采纳和证据引用。
    for field in ("source_quote_date", "source_id", "sample_id", "acceptance_status",
                  "acceptance_basis", "evidence_file", "evidence_sha256", "source_path"):
        if row.get(field) is not None:
            evidence[field] = row[field]
    return {
        **identity, "reference_price_minor": positive_integer(amount, "reference_price_minor"),
        "currency": currency, "source": nonempty(row, "source"),
        "source_url": source_url, "source_name": nonempty(row, "source_name"),
        "captured_at": captured_at(row),
        "match_kind": match_kind,
        "evidence": evidence,
    }


def normalize_image(row, project_root: Path):
    category = nonempty(row, "category")
    if category not in db.HARDWARE_CATEGORIES:
        raise ValueError("unsupported image category")
    file_key = nonempty(row, "file_key")
    if not file_key.startswith("data/media/"):
        raise ValueError("file_key must be inside data/media/")
    path = child_path(project_root.resolve(), file_key)
    digest = nonempty(row, "sha256")
    if not re.fullmatch("[0-9a-f]{64}", digest) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Image hash mismatch: {file_key}")
    mime_type = nonempty(row, "mime_type")
    if not mime_type.startswith("image/"):
        raise ValueError("mime_type must be an image type")
    return {
        "category": category,
        "manufacturer_id": UUID(row["manufacturer_id"]) if row.get("manufacturer_id") else None,
        "file_key": file_key, "sha256": digest, "mime_type": mime_type,
        "width": positive_integer(row.get("width"), "width"),
        "height": positive_integer(row.get("height"), "height"),
        "source": nonempty(row, "source"), "source_url": row.get("source_url"),
        "captured_at": captured_at(row), "fallback": object_field(row, "fallback"),
    }


def price_id(row):
    key = [str(row["product_id"]), row["source"], row["source_url"], row["captured_at"].isoformat()]
    return uuid5(NAMESPACE, json.dumps(key, separators=(",", ":")))


def unique_rows(rows, identity):
    result = {}
    for row in rows:
        key = identity(row)
        if key in result and row != result[key]:
            raise ValueError(f"Conflicting duplicate observation or image combination: {key}")
        result[key] = row
    return list(result.values())


async def import_reference_catalog(engine, price_rows=(), image_rows=(), *, project_root: Path):
    """Validate all files first, then commit prices and image assignments in one transaction.

    Missing price rows are counted but produce no fake observations. Repeated source observations
    reuse their identity; changing an existing observation is an error, not a silent overwrite.
    """
    prepared_prices = [normalize_price(row) for row in price_rows]
    missing_prices = sum(row is None for row in prepared_prices)
    prices = [row for row in prepared_prices if row is not None]
    images = unique_rows([normalize_image(row, project_root) for row in image_rows],
                         lambda row: (row["category"], row["manufacturer_id"]))
    summary = {"prices_input": len(prepared_prices), "prices_missing": missing_prices,
               "prices_inserted": 0, "prices_reused": 0, "images_input": len(image_rows),
               "images_inserted": 0, "images_updated": 0, "images_reused": 0}
    async with engine.begin() as connection:
        await connection.execute(sa.text("SELECT pg_advisory_xact_lock(79141003)"))
        product_ids = set((await connection.execute(sa.select(db.products.c.id))).scalars())
        identifiers = dict((await connection.execute(sa.select(
            db.product_identifiers.c.value, db.product_identifiers.c.product_id,
        ).where(db.product_identifiers.c.scheme == "opendb"))).all())
        for row in prices:
            if "opendb_key" in row:
                key = row.pop("opendb_key")
                if key not in identifiers:
                    raise ValueError(f"OpenDB product not imported: {key}")
                row["product_id"] = identifiers[key]
            if row["product_id"] not in product_ids:
                raise ValueError(f"Unknown product: {row['product_id']}")
            row["id"] = price_id(row)
        prices = unique_rows(prices, lambda row: row["id"])
        old_prices = {row["id"]: row for row in (await connection.execute(
            sa.select(db.product_reference_prices))).mappings()}
        additions = []
        for row in prices:
            if old := old_prices.get(row["id"]):
                if any(old[field] != value for field, value in row.items()):
                    raise ValueError(f"Stored source observation changed: {row['id']}")
                summary["prices_reused"] += 1
            else:
                additions.append(row)
        for start in range(0, len(additions), 1000):
            await connection.execute(insert(db.product_reference_prices), additions[start:start + 1000])
        summary["prices_inserted"] = len(additions)
        manufacturers = set((await connection.execute(sa.select(db.manufacturers.c.id))).scalars())
        existing_images = {(row["category"], row["manufacturer_id"]): row for row in (
            await connection.execute(sa.select(db.category_manufacturer_images))).mappings()}
        for row in images:
            if row["manufacturer_id"] is not None and row["manufacturer_id"] not in manufacturers:
                raise ValueError(f"Unknown image manufacturer: {row['manufacturer_id']}")
            key = (row["category"], row["manufacturer_id"])
            if old := existing_images.get(key):
                if all(old[field] == value for field, value in row.items()):
                    summary["images_reused"] += 1
                    continue
                await connection.execute(db.category_manufacturer_images.update().where(
                    db.category_manufacturer_images.c.id == old["id"]).values(**row))
                summary["images_updated"] += 1
            else:
                await connection.execute(db.category_manufacturer_images.insert().values(**row))
                summary["images_inserted"] += 1
    return summary
