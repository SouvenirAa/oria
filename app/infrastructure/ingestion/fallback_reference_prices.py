"""Deterministic category proxy prices and explicitly synthetic development estimates.

Observed model matches are retained. An unrelated donor or generated value never
becomes an observed price for the recipient product, and never changes its specs.
"""

from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import random

from app.infrastructure.ingestion.zol_matching import price_minor


DEFAULT_SEED = 20261017


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("price timestamps must include a timezone")
    return parsed


def _rng(seed, *keys):
    digest = hashlib.sha256(_canonical([seed, *keys]).encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _identities(row):
    evidence = row.get("evidence") or {}
    identities = set()
    for source_id in (row.get("source_id"), evidence.get("catalog_source_id"), evidence.get("source_id")):
        if source_id is not None:
            identities.add(("id", str(source_id)))
    if row.get("source_url"):
        identities.add(("url", row["source_url"]))
    return identities


def _unique_products(rows):
    result = {}
    for row in rows:
        key = row["product_id"]
        if key in result and result[key] != row:
            raise ValueError(f"conflicting duplicate local product: {key}")
        result[key] = row
    return result


def fill_reference_prices(products, catalog, matches, *, seed=DEFAULT_SEED, generated_at=None):
    """Return one row/status per local product plus category range evidence.

    Duplicate catalog products contribute one latest observed quote. Only actual
    positive ZOL prices set each category's fixed bounds. Re-importing this output
    as matches preserves it unchanged, including its original evidence/timestamps.
    """
    local = _unique_products(products)
    kept = {}
    used = set()
    for row in matches:
        key = row["product_id"]
        if key not in local:
            raise ValueError(f"matched product absent from local export: {key}")
        if row.get("category", local[key]["category"]) != local[key]["category"]:
            raise ValueError(f"matched category differs from local product: {key}")
        if price_minor(row) is None:
            continue
        if key in kept and kept[key] != row:
            raise ValueError(f"conflicting duplicate matched price: {key}")
        kept[key] = row
        if row.get("match_kind") != "synthetic_estimate":
            used.update(_identities(row))

    sources = {}
    source_keys = {}
    skipped = Counter()
    for row in catalog:
        if (row.get("source", "zol") != "zol" or row.get("discontinued")
                or row.get("match_kind") in {"synthetic_estimate", "random_category_proxy"}):
            skipped["not_an_active_observed_zol_quote"] += 1
            continue
        amount = price_minor(row)
        if amount is None:
            skipped["no_positive_observed_price"] += 1
            continue
        if not row.get("source_url") or not row.get("name"):
            raise ValueError("a priced catalog product needs its actual source URL and name")
        observed_at = _time(row["captured_at"])
        identities = _identities(row)
        known_keys = {source_keys[identity] for identity in identities if identity in source_keys}
        if len(known_keys) > 1:
            raise ValueError("conflicting catalog source identities")
        source_key = next(iter(known_keys)) if known_keys else min(identities)
        previous = sources.get(source_key)
        normalized = {**row, "reference_price_minor": amount}
        if previous is None or observed_at > _time(previous["captured_at"]):
            chosen = normalized
        elif observed_at == _time(previous["captured_at"]):
            if amount != previous["reference_price_minor"] or row["source_url"] != previous["source_url"]:
                raise ValueError(f"conflicting catalog observation: {source_key}")
            # Page duplicates can differ in display text/evidence. A stable tie-break
            # avoids input order changing the donor when timestamps/amounts agree.
            chosen = max((previous, normalized), key=lambda value: _canonical(
                {key: item for key, item in value.items() if key not in {"category", "categories"}}))
        else:
            chosen = previous
        categories = set(row.get("categories") or [row["category"]])
        if previous:
            categories.update(previous["categories"])
        sources[source_key] = {**chosen, "category": min(categories), "categories": sorted(categories)}
        for identity in identities:
            source_keys[identity] = source_key

    by_category = defaultdict(list)
    for row in sources.values():
        for category in row.get("categories") or [row["category"]]:
            by_category[category].append(row)
    for rows in by_category.values():
        rows.sort(key=lambda row: (str(row.get("source_id", "")), row["source_url"]))

    if generated_at is not None:
        _time(generated_at)
    rows_by_id = dict(kept)
    statuses = {}
    bases = {}
    for category in sorted({row["category"] for row in local.values()}):
        observed = by_category.get(category, [])
        remaining = sorted((row for key, row in local.items()
                            if row["category"] == category and key not in kept),
                           key=lambda row: row["product_id"])
        available = [row for row in observed if not (_identities(row) & used)]
        category_random = _rng(seed, category, "category_proxy_pairing_v1")
        category_random.shuffle(remaining)
        category_random.shuffle(available)
        basis = None
        if observed:
            amounts = [row["reference_price_minor"] for row in observed]
            low = max(1, (min(amounts) * 8 + 999) // 1000)
            high = max(amounts) * 12 // 1000
            entries = [{"source_id": row.get("source_id"), "source_url": row["source_url"],
                        "reference_price_minor": row["reference_price_minor"],
                        "captured_at": row["captured_at"]} for row in observed]
            basis = {
                "category": category, "observed_count": len(entries),
                "min_observed_minor": min(amounts), "max_observed_minor": max(amounts),
                "lower_integer_cny": low, "upper_integer_cny": high,
                "range_rule": "ceil(min_observed_CNY * 0.8)..floor(max_observed_CNY * 1.2); minimum 1 CNY",
                "observations_sha256": hashlib.sha256(_canonical(entries).encode()).hexdigest(),
                "latest_observed_at": max(observed, key=lambda row: _time(row["captured_at"]))["captured_at"],
            }
            bases[category] = {**basis, "observations": entries}
        for index, product in enumerate(remaining):
            common = {"product_id": product["product_id"], "category": category,
                      "brand": product.get("brand")}
            if index < len(available):
                donor = available[index]
                rows_by_id[product["product_id"]] = {
                    **common, "source": "zol_proxy", "source_url": donor["source_url"],
                    "source_name": donor["name"], "captured_at": donor["captured_at"],
                    "reference_price_minor": donor["reference_price_minor"],
                    "match_kind": "random_category_proxy",
                    "evidence": {
                        "catalog_source_id": donor.get("source_id"), "seed": seed,
                        "algorithm": "category_proxy_pairing_v1: SHA256 category seed; sorted inputs; Random.shuffle; one-to-one",
                        "reason": "unused observed quote randomly assigned within category; recipient model is not verified",
                        "same_product_verified": False,
                        "donor": {"source_id": donor.get("source_id"), "name": donor["name"],
                                  "source_url": donor["source_url"], "category": category,
                                  "reference_price_minor": donor["reference_price_minor"],
                                  "captured_at": donor["captured_at"], "evidence": donor.get("evidence", {})},
                    },
                }
                used.update(_identities(donor))
            elif basis and basis["lower_integer_cny"] <= basis["upper_integer_cny"]:
                generator = _rng(seed, category, product["product_id"], "category_uniform_integer_cny_v1")
                amount = generator.randint(basis["lower_integer_cny"], basis["upper_integer_cny"]) * 100
                rows_by_id[product["product_id"]] = {
                    **common, "source": "oria_synthetic", "source_url": None,
                    "source_name": f"{category} 类别范围生成参考价",
                    "captured_at": generated_at or basis["latest_observed_at"],
                    "reference_price_minor": amount, "match_kind": "synthetic_estimate",
                    "evidence": {"seed": seed, "algorithm": "category_uniform_integer_cny_v1: SHA256 product seed; Random.randint inclusive",
                                 "generation_probability": 1, "same_product_verified": False,
                                 "reason": "no unused observed category quote remains; synthetic development estimate",
                                 "timestamp_semantics": "generation time" if generated_at else "latest basis snapshot capture time",
                                 "price_basis": basis},
                }
            else:
                reason = "category_has_no_observed_positive_price" if not basis else "no_positive_integer_inside_observed_range"
                rows_by_id[product["product_id"]] = {
                    **common, "reference_price_minor": None, "match_kind": "missing",
                    "evidence": {"reason": reason, "seed": seed},
                }
        for key, row in rows_by_id.items():
            if local[key]["category"] == category:
                statuses[key] = {"product_id": key, "category": category,
                                 "status": row.get("match_kind", "reference_candidate"),
                                 "reference_price_minor": price_minor(row),
                                 "preserved_input": key in kept}
    output = [rows_by_id[key] for key in sorted(local)]
    summary = {
        "products": len(local), "catalog_observed_products": len(sources),
        "preserved_input_prices": len(kept), "seed": seed,
        "fallback_strategy": "unused category observed donors, then 100% uniform integer synthetic estimates",
        "match_kind_counts": dict(Counter(row.get("match_kind", "reference_candidate") for row in output)),
        "by_category": {category: dict(Counter(row["status"] for row in statuses.values() if row["category"] == category))
                        for category in sorted({row["category"] for row in local.values()})},
        "catalog_rows_skipped": dict(skipped),
        "notes": "Reference/proxy/synthetic prices are separate from exact retail offers; no network, DB or specification changes.",
    }
    return output, [statuses[key] for key in sorted(statuses)], bases, summary
