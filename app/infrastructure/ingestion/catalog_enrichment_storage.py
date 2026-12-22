"""Import the frozen price and display-image selection, without importing reviews."""

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from uuid import UUID, uuid5
import xml.etree.ElementTree as ET

from PIL import Image
import sqlalchemy as sa

from app.infrastructure.db import schema as db
from app.infrastructure.ingestion.reference_catalog_storage import (
    normalize_price, positive_integer, price_id,
)


NAMESPACE = UUID("e5c048ca-d8d0-42ce-8138-48c415507679")
DEFAULT_PATHS = {
    "price_mapping": "data/reports/d3/simulated-prices-20261018/product-price-mapping.jsonl",
    "reference_prices": "data/reports/d3/hybrid-enrichment-20261018/preparation-v2/prepared-reference-prices.jsonl",
    "estimates": "data/reports/d3/hybrid-enrichment-20261018/preparation-v2/development-estimates.jsonl",
    "simulations": "data/reports/d3/simulated-prices-20261018/simulated-prices.jsonl",
    "image_mapping": "data/media/zol-gallery-20261018-metadata/product-display-images-v1.jsonl",
}
PRICE_FIELDS = {
    "observed_reference": "reference_price_minor",
    "similar_spec_estimate": "estimated_reference_price_minor",
    "simulated_spec_price": "simulated_price_minor",
}
LAYERS = {"matched_zol_product", "comparable_same_brand", "category_brand_shared", "category_generic"}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def local_path(root, key):
    path = (root / key).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Missing file or path outside project: {key}")
    return path


def records(path):
    def invalid(value):
        raise ValueError(f"Non-finite JSON number: {value}")

    with path.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line, parse_constant=invalid)
            if not isinstance(row, dict):
                raise ValueError(f"Expected JSON object: {path}:{line_number}")
            yield line_number, row


def required_text(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be nonempty")
    return value


def identity(row):
    try:
        return UUID(required_text(row, "product_id"))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError("Invalid product_id") from error


def inspect_image(path):
    """Decode raster images, or read the dimensions of a local SVG."""
    try:
        if path.suffix.lower() == ".svg":
            element = ET.parse(path).getroot()
            if element.tag != "{http://www.w3.org/2000/svg}svg":
                raise ValueError("Expected SVG image")
            dimensions = []
            for field in ("width", "height"):
                value = element.get(field, "")
                if not re.fullmatch(r"[0-9]+(?:\.0+)?(?:px)?", value):
                    raise ValueError("SVG image needs explicit integer dimensions")
                dimensions.append(int(float(value.removesuffix("px"))))
            return "image/svg+xml", *dimensions
        with Image.open(path) as picture:
            mime, width, height = Image.MIME.get(picture.format), *picture.size
            picture.verify()
        if mime is None:
            raise ValueError("Unrecognized image MIME type")
        return mime, width, height
    except (OSError, ET.ParseError, Image.UnidentifiedImageError) as error:
        raise ValueError(f"Invalid image: {path.name}") from error


def prepare_enrichment(project_root: Path, *, paths=None):
    """Read immutable inputs and validate every selected local image before any SQL."""
    root = project_root.resolve()
    paths = DEFAULT_PATHS if paths is None else paths
    if set(paths) != set(DEFAULT_PATHS):
        raise ValueError("Expected exactly five input paths")
    files = {key: local_path(root, value) for key, value in paths.items()}
    inputs = {key: {"file": path.relative_to(root).as_posix(), "sha256": file_hash(path),
                    "bytes": path.stat().st_size} for key, path in files.items()}

    def provenance(key, line):
        return {"file": inputs[key]["file"], "sha256": inputs[key]["sha256"], "line": line}

    defaults = {}
    amounts = {}
    for _, row in records(files["price_mapping"]):
        product_id = identity(row)
        kind = row.get("price_kind")
        if product_id in defaults:
            raise ValueError(f"Duplicate product_id in price mapping: {product_id}")
        if kind not in PRICE_FIELDS or row.get("category") not in db.HARDWARE_CATEGORIES:
            raise ValueError("Unsupported price kind or category")
        if row.get("currency") != "CNY":
            raise ValueError("Default price currency must be CNY")
        amount = positive_integer(row.get("default_price_minor"), "default_price_minor")
        if positive_integer(row.get(PRICE_FIELDS[kind]), PRICE_FIELDS[kind]) != amount:
            raise ValueError("Default price differs from selected price amount")
        if any(row.get(field) is not None for other, field in PRICE_FIELDS.items() if other != kind):
            raise ValueError("Ambiguous multiple default price kinds")
        defaults[product_id] = {"product_id": product_id, "category": row["category"],
            "name": row.get("name"), "default_price_minor": amount,
            "default_price_kind": kind, "default_price_currency": "CNY"}
        amounts[product_id] = kind
    if not defaults:
        raise ValueError("Empty price mapping")

    references, estimates = [], []
    seen_prices = set()
    for key, expected_kind in (("reference_prices", "observed_reference"),
                               ("estimates", "similar_spec_estimate"),
                               ("simulations", "simulated_spec_price")):
        for line, row in records(files[key]):
            product_id = identity(row)
            target = defaults.get(product_id)
            if target is None or amounts[product_id] != expected_kind or product_id in seen_prices:
                raise ValueError(f"Unknown, duplicate or inconsistent price product: {product_id}")
            if row.get("category", target["category"]) != target["category"]:
                raise ValueError("Price category differs from mapping")
            currency = row.get("currency")
            # Older ZOL directory records already store normalized CNY minor units.
            # Preserve the missing source field in evidence instead of changing raw data.
            if currency is None and expected_kind == "observed_reference" and row.get("source") == "zol":
                currency = "CNY"
            if currency != "CNY":
                raise ValueError("Imported price currency must be CNY")
            amount = positive_integer(row.get(PRICE_FIELDS[expected_kind]), PRICE_FIELDS[expected_kind])
            if amount != target["default_price_minor"]:
                raise ValueError(f"Price amount differs from mapping: {product_id}")
            evidence = {"source_record": row, "import_provenance": provenance(key, line)}
            if expected_kind == "observed_reference":
                markers = f"{row.get('source', '')}_{row.get('match_kind', '')}"
                if re.search(r"(?:^|_)(?:random|synthetic|proxy)(?:_|$)", markers):
                    raise ValueError("Random proxy or synthetic estimate is not a source reference")
                prepared = normalize_price(row)
                prepared["id"] = price_id(prepared)
                prepared["evidence"] = evidence
                references.append(prepared)
            else:
                if row.get("price_kind") != expected_kind:
                    raise ValueError("Estimate price_kind differs from mapping")
                version_key = "rule_version" if expected_kind == "similar_spec_estimate" else "method_version"
                version = required_text(row, version_key)
                confidence = row.get("confidence")
                if confidence not in {"medium", "low", "very_low"}:
                    raise ValueError("Invalid estimate confidence")
                digest = fingerprint(row)
                estimates.append({"id": uuid5(NAMESPACE, f"estimate:{product_id}:{expected_kind}:{version}:{digest}"),
                    "product_id": product_id, "estimate_kind": expected_kind, "amount_minor": amount,
                    "currency": "CNY", "method_version": version, "confidence": confidence,
                    "input_fingerprint": digest, "evidence": evidence})
            seen_prices.add(product_id)
    if seen_prices != set(defaults):
        raise ValueError("Missing price detail records")

    assets, images, checked_paths, seen_images = {}, [], {}, set()
    for line, row in records(files["image_mapping"]):
        product_id = identity(row)
        if product_id not in defaults or product_id in seen_images:
            raise ValueError(f"Unknown or duplicate image mapping product: {product_id}")
        if row.get("category") != defaults[product_id]["category"]:
            raise ValueError("Image mapping category differs from product")
        main, details = row.get("main_image"), row.get("detail_images")
        if not isinstance(main, dict) or not isinstance(details, list) or len(details) > 7:
            raise ValueError("Expected one main image and at most seven detail images")
        metadata = {key: value for key, value in row.items()
                    if key not in {"main_image", "detail_images", "review_images"}}
        product_hashes = set()
        for order, picture in enumerate([main, *details], 1):
            role = "main" if order == 1 else "detail"
            if not isinstance(picture, dict) or picture.get("role") != role or type(picture.get("sort_order")) is not int or picture["sort_order"] != order:
                raise ValueError("Invalid image role or sort_order")
            if picture.get("class_name") in {"评测图解", "硬件评测", "评测图"}:
                raise ValueError("Review image cannot be a display image")
            key = required_text(picture, "file_key")
            if not key.startswith("data/media/") or ".." in Path(key).parts:
                raise ValueError("Image path must be inside data/media")
            path = local_path(root, key)
            if not path.is_relative_to((root / "data/media").resolve()):
                raise ValueError("Image path escapes media directory")
            digest = required_text(picture, "sha256")
            if not re.fullmatch("[0-9a-f]{64}", digest) or digest in product_hashes:
                raise ValueError("Invalid or duplicate image SHA256")
            if key not in checked_paths:
                actual_hash = file_hash(path)
                if actual_hash != digest:
                    raise ValueError(f"Image hash mismatch: {key}")
                mime, width, height = inspect_image(path)
                checked_paths[key] = (actual_hash, mime, width, height, path.stat().st_size)
            actual_hash, mime, width, height, size = checked_paths[key]
            if (actual_hash, mime, width, height) != (digest, picture.get("mime_type"),
                    positive_integer(picture.get("width"), "width"), positive_integer(picture.get("height"), "height")):
                raise ValueError(f"Image dimensions, MIME or SHA mismatch: {key}")
            asset = {"id": uuid5(NAMESPACE, "asset:" + digest), "file_key": key,
                     "sha256": digest, "mime_type": mime, "width": width, "height": height, "byte_size": size}
            if old := assets.get(digest):
                if any(old[field] != asset[field] for field in ("mime_type", "width", "height", "byte_size")):
                    raise ValueError("Conflicting metadata for shared image content")
                if key < old["file_key"]:
                    assets[digest] = asset
            else:
                assets[digest] = asset
            layer = picture.get("image_layer", row.get("layer"))
            if layer not in LAYERS:
                raise ValueError("Invalid image_layer")
            donor = picture.get("reference_product_id", row.get("reference_product_id"))
            reference_id = UUID(donor) if donor is not None else None
            if reference_id is not None and (reference_id not in defaults or
                    defaults[reference_id]["category"] != defaults[product_id]["category"]):
                raise ValueError("Unknown or different-category image reference product")
            images.append({"id": uuid5(NAMESPACE, f"image:{product_id}:{order}"), "product_id": product_id,
                "asset_id": asset["id"], "role": role, "sort_order": order, "image_layer": layer,
                "reference_product_id": reference_id, "source_metadata": {"image": picture,
                    "mapping": metadata, "import_provenance": provenance("image_mapping", line)}})
            if role == "main":
                defaults[product_id]["main_image_asset_id"] = asset["id"]
            product_hashes.add(digest)
        seen_images.add(product_id)
    if seen_images != set(defaults):
        raise ValueError("Missing image mapping products")
    summary = {"products": len(defaults), "reference_prices": len(references),
        "estimate_kinds": dict(Counter(row["estimate_kind"] for row in estimates)),
        "media_assets": len(assets), "image_roles": dict(Counter(row["role"] for row in images)),
        "reviews_imported": 0, "local_image_paths_verified": len(checked_paths)}
    return {"references": references, "estimates": estimates, "assets": list(assets.values()),
            "images": images, "defaults": list(defaults.values()), "input_files": list(inputs.values()),
            "summary": summary, "project_root": root}


def verify_inputs(prepared):
    for item in prepared["input_files"]:
        path = local_path(prepared["project_root"], item["file"])
        if path.stat().st_size != item["bytes"] or file_hash(path) != item["sha256"]:
            raise ValueError(f"Input file changed after preflight: {item['file']}")


async def insert_immutable(connection, table, rows):
    inserted = reused = 0
    for start in range(0, len(rows), 500):
        batch = rows[start:start + 500]
        stored = {row["id"]: row for row in (await connection.execute(
            sa.select(table).where(table.c.id.in_([row["id"] for row in batch])))).mappings()}
        additions = []
        for row in batch:
            if old := stored.get(row["id"]):
                if any(old[field] != value for field, value in row.items()):
                    raise ValueError(f"Stored {table.name} record conflicts with input: {row['id']}")
                reused += 1
            else:
                additions.append(row)
        if additions:
            await connection.execute(table.insert(), additions)
            inserted += len(additions)
    return {"inserted": inserted, "reused": reused}


async def import_catalog_enrichment(engine, prepared):
    """Import immutable details and update product summaries atomically."""
    verify_inputs(prepared)
    summary = deepcopy(prepared["summary"])
    async with engine.begin() as connection:
        await connection.execute(sa.text("SELECT pg_advisory_xact_lock(79141003)"))
        products = {row["id"]: row for row in (await connection.execute(sa.select(
            db.products.c.id, db.products.c.category, db.products.c.default_price_minor,
            db.products.c.default_price_kind, db.products.c.default_price_currency,
            db.products.c.main_image_asset_id))).mappings()}
        selected = {row["product_id"]: row for row in prepared["defaults"]}
        if set(products) != set(selected):
            raise ValueError("Database product ID set differs from import mapping")
        if any(products[key]["category"] != row["category"] for key, row in selected.items()):
            raise ValueError("Database product category differs from import mapping")
        for key, table in (("references", db.product_reference_prices),
                           ("estimates", db.product_price_estimates),
                           ("assets", db.media_assets), ("images", db.product_images)):
            summary[key] = await insert_immutable(connection, table, prepared[key])
        fields = ("default_price_minor", "default_price_kind", "default_price_currency", "main_image_asset_id")
        updates = [{"_product_id": key, **{field: row[field] for field in fields}}
                   for key, row in selected.items()
                   if any(products[key][field] != row[field] for field in fields)]
        statement = db.products.update().where(db.products.c.id == sa.bindparam("_product_id")).values(
            **{field: sa.bindparam(field) for field in fields})
        for start in range(0, len(updates), 1000):
            await connection.execute(statement, updates[start:start + 1000])
        summary["products_updated"] = len(updates)
        checks = {}
        checks["default_price_mismatches"] = (await connection.execute(sa.text("""
            SELECT count(*) FROM products p WHERE p.default_price_minor IS NULL OR NOT (
              (p.default_price_kind='observed_reference' AND EXISTS (
                SELECT 1 FROM product_reference_prices r WHERE r.product_id=p.id
                AND r.reference_price_minor=p.default_price_minor AND r.currency=p.default_price_currency))
              OR (p.default_price_kind IN ('similar_spec_estimate','simulated_spec_price') AND EXISTS (
                SELECT 1 FROM product_price_estimates e WHERE e.product_id=p.id
                AND e.estimate_kind=p.default_price_kind AND e.amount_minor=p.default_price_minor
                AND e.currency=p.default_price_currency)))"""))).scalar_one()
        checks["main_image_mismatches"] = (await connection.execute(sa.text("""
            SELECT count(*) FROM products p WHERE p.main_image_asset_id IS NULL OR NOT EXISTS (
              SELECT 1 FROM product_images i WHERE i.product_id=p.id AND i.role='main'
              AND i.sort_order=1 AND i.asset_id=p.main_image_asset_id)"""))).scalar_one()
        checks["invalid_image_groups"] = (await connection.execute(sa.text("""
            SELECT count(*) FROM (SELECT product_id FROM product_images GROUP BY product_id
              HAVING count(*)>8 OR count(*) FILTER (WHERE role='main')<>1
              OR min(sort_order)<>1 OR max(sort_order)<>count(*)) q"""))).scalar_one()
        checks["review_image_rows"] = (await connection.execute(sa.text(
            "SELECT count(*) FROM product_images WHERE role NOT IN ('main','detail')"))).scalar_one()
        if any(checks.values()):
            raise ValueError(f"Post-import consistency failure: {checks}")
        verify_inputs(prepared)
        summary["consistency_checks"] = checks
    summary["committed"] = True
    return summary
