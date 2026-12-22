"""Offline K3 catalog identity/alias matching; never infer compatibility or merge SKUs."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid5

from .contracts import SourceRegion, canonical_json, file_sha256, identity

NORMALIZER_VERSION = "k3-exact-protected-nfkc:v1"
MATCHER_VERSION = "k3-subject-not-mention:v1.1"
MATCHER_IMPLEMENTATION_VERSION = "k3-token-position:v1.1"
TRUSTED_SUBJECT_BASES = {"document_title", "main_heading", "declared_subject_scope", "request_subject_scope"}
_EXTRA_SUFFIX = re.compile(r"^\s*(?:[-(/]\s*)?(ti|super|xtx?|x3d|wifi|d[45]|ddr[3456]|laptop|mobile|max-q|oc|v[2-9]|kf|hx|ax|ac|ii|iii|iv|xl|max|plus|pro|ice|rgb|argb|x|g|k|f|m)\b", re.I)
_EXTRA_SUFFIX_AT_POSITION = re.compile(_EXTRA_SUFFIX.pattern[1:], _EXTRA_SUFFIX.flags)
_IDENTITY_WORD_CHAR = re.compile(r"[\w.-]")


def normalize_alias(value):
    """Only reversible-by-source orthography; suffix presence and capacities survive."""
    value = unicodedata.normalize("NFKC", value).casefold()
    value = value.translate(str.maketrans({"‐":"-", "‑":"-", "–":"-", "−":"-", "—":"-"}))
    value = re.sub(r"\bwi[ -]?fi\b", "wifi", value)
    return " ".join(value.split())


def _tokens(text):
    return re.findall(r"[\w.-]+", text)


def _anchor(alias):
    tokens = [x for x in _tokens(alias) if any(c.isdigit() for c in x)]
    if not tokens:
        tokens = [x for x in _tokens(alias) if len(x)>=3]
    return max(tokens, key=lambda x:(len(x),x), default=None)


def _protected(product):
    spec = product.get("spec", {})
    capacity = next((spec[k] for k in ("capacity_gb", "total_capacity_gb", "vram_gb") if spec.get(k) is not None), None)
    return {"capacity_gb":capacity, "ram_type":spec.get("ram_type"), "module_count":spec.get("module_count"),
            "pcb_revision":product.get("pcb_revision"), "variant":product.get("variant")}


def assemble_catalog(products, sources=()):
    """Pure construction for fixtures and the frozen canonical product projection."""
    products = sorted(products,key=lambda x:x["product_id"])
    if len({x["product_id"] for x in products}) != len(products):
        raise ValueError("Duplicate canonical product UUID")
    aliases = []
    for product in products:
        evidence = {"source_path":product.get("source_path"), "source_sha256":product.get("source_sha256"),
                    "source_key":product.get("source_key")}
        expressions = [(product["name"], "canonical_name", "/metadata/name", "product")]
        brand = product.get("manufacturer_name")
        if brand and normalize_alias(product["name"]).startswith(normalize_alias(brand)+" "):
            # Prefix removal is scoped to this known catalog manufacturer; never a global bare-model alias.
            original = product["name"]
            prefix = re.match(re.escape(brand)+r"\s+", original, re.I)
            if prefix:
                expressions.append((original[prefix.end():],"manufacturer_scoped_name","/metadata/name","product"))
        if product.get("model"):
            expressions.append((product["model"], "model_field", "/metadata/model", "model"))
        for index, item in enumerate(product.get("identifiers", [])):
            if item.get("scheme") == "mpn" and item.get("source_json_pointer"):
                key = normalize_alias(item["value"])
                level = "product" if len(key) >= 6 and any(c.isdigit() for c in key) else "scope_term"
                expressions.append((item["value"], "mpn", item.get("source_json_pointer"), level))
        seen = set()
        for raw, kind, pointer, level in expressions:
            normalized = normalize_alias(raw)
            if not normalized or (normalized,kind) in seen:
                continue
            seen.add((normalized,kind))
            aliases.append({"alias_id":identity("alias",product["product_id"],kind,raw),
                "product_id":product["product_id"],"category":product["category"],"manufacturer_name":brand,
                "alias_text":raw,"normalized_alias":normalized,"alias_language":"und","alias_type":kind,
                "target_level":level,"normalizer_version":NORMALIZER_VERSION,
                "review_status":"existing_catalog_identity" if level=="product" else "candidate_model_scope",
                "approval_status":"approved" if level=="product" else "candidate",
                "approval_basis":"frozen_catalog_orthography_or_identifier_only" if level=="product" else None,
                "compatibility_approved":False,
                "source":{**evidence,"source_json_pointer":pointer},
                "normalization_is_search_key_not_rewritten_source":True})
    grouped = defaultdict(set)
    for alias in aliases:
        grouped[(alias["category"],normalize_alias(alias.get("manufacturer_name") or ""),alias["normalized_alias"])].add(alias["product_id"])
    conflicts = [{"conflict_id":identity("alias-conflict",key,sorted(ids)), "category":key[0],"manufacturer_key":key[1],
                  "normalized_alias":key[2],"product_ids":sorted(ids),"resolution":"retain_ambiguity_no_auto_merge"}
                 for key,ids in sorted(grouped.items()) if len(ids)>1]
    collision_keys = {(x["category"],x["manufacturer_key"],x["normalized_alias"]) for x in conflicts}
    for alias in aliases:
        key = alias["category"],normalize_alias(alias.get("manufacturer_name") or ""),alias["normalized_alias"]
        if key in collision_keys:
            alias["review_status"] = "ambiguous"
            alias["approval_status"] = "candidate"
            alias["approval_basis"] = None
    aliases.sort(key=lambda x:x["alias_id"])
    version = "catalog-aliases:"+hashlib.sha256(canonical_json(aliases).encode("utf-8")).hexdigest()
    for alias in aliases:
        alias["dictionary_version"] = version
    index = defaultdict(list)
    for alias in aliases:
        anchor = _anchor(alias["normalized_alias"])
        if anchor:
            index[anchor].append(alias)
    return {"products":products,"aliases":aliases,"conflicts":conflicts,"sources":list(sources),
            "dictionary_version":version,"summary":{"products":len(products),"aliases":len(aliases),
            "alias_conflicts":len(conflicts),"normalizer_version":NORMALIZER_VERSION,"database_connected":False},
            "_index":dict(index),"_by_id":{x["product_id"]:x for x in products}}


def build_catalog(root):
    """Rehydrate canonical identities using the same immutable snapshot and approved override."""
    from app.infrastructure.ingestion.opendb import PRODUCT_NAMESPACE, verify_snapshot
    from app.infrastructure.ingestion.corrections import load_corrections
    from app.infrastructure.ingestion.normalization import MAPPING_VERSION, normalize_record
    root = Path(root).resolve()
    frozen = root/"data/knowledge/batches/k3-cleaning-matching-20261025/metadata/catalog-input-manifest.json"
    for entry in json.loads(frozen.read_text(encoding="utf-8"))["files"]:
        if file_sha256(root/entry["path"]) != entry["sha256"]:
            raise ValueError("Frozen catalog dependency changed: "+entry["path"])
    snapshot = verify_snapshot(root, root/"data/manifests/opendb-snapshot.json")
    corrections = load_corrections(snapshot)
    by_key = {f"{x.category}/{x.source_id}":x for x in snapshot.records}
    products, sources = {}, []
    for record in snapshot.records:
        source_key = f"{record.category}/{record.source_id}"
        canonical_key = corrections.get(source_key,{}).get("target_key",source_key)
        target = by_key[canonical_key]
        if record.parse_error or not isinstance(record.raw,dict) or record.raw.get("opendb_id") != record.source_id:
            raise ValueError("Invalid frozen source identity: "+source_key)
        product_id = str(uuid5(PRODUCT_NAMESPACE,"opendb/"+canonical_key))
        source_path = (snapshot.root/record.path).relative_to(root).as_posix()
        sources.append({"source_key":source_key,"canonical_source_key":canonical_key,"product_id":product_id,
                        "source_path":source_path,"source_sha256":record.sha256,
                        "approved_override":source_key in corrections})
        if product_id in products:
            continue
        mapped = normalize_record(target.category,target.raw,schema=snapshot.schemas[target.category])
        if mapped["quarantined"]:
            raise ValueError("Canonical product is quarantined: "+canonical_key)
        identifiers = []
        for item in mapped["identifiers"]:
            locator = None
            for n, part in enumerate(target.raw.get("metadata",{}).get("part_numbers",[]) or []):
                if isinstance(part,str) and part.strip()==item["value"]:
                    locator = f"/metadata/part_numbers/{n}"
                    break
            if locator is None:
                for n, original in enumerate(target.raw.get("identifiers",{}).get("identifiers",[]) or []):
                    if isinstance(original,dict) and original.get("type")==item["scheme"] and str(original.get("value","")).strip()==item["value"]:
                        locator = f"/identifiers/identifiers/{n}/value"
                        break
            identifiers.append({**item,"source_json_pointer":locator})
        product = {**mapped["product"],"product_id":product_id,"category":target.category,
                   "manufacturer_name":mapped["manufacturer_name"],"identifiers":identifiers,
                   "source_key":canonical_key,"source_path":(snapshot.root/target.path).relative_to(root).as_posix(),
                   "source_sha256":target.sha256,"spec":{key:mapped["spec"].get(key) for key in [
                       "capacity_gb","total_capacity_gb","vram_gb","ram_type","module_count"]},
                   "pcb_revision":None}
        product["protected_identity"] = _protected(product)
        products[product_id] = product
    # This is only an ID/category reconciliation against the already imported product set.
    # No price/source/name from this file is used as a knowledge identity or alias.
    adopted = {}
    mapping = root/"data/prices/import/20261020/product-price-mapping.jsonl"
    with mapping.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["product_id"] in adopted:
                raise ValueError("Duplicate adoption ID")
            adopted[row["product_id"]] = row["category"]
    if {key:value["category"] for key,value in products.items()} != adopted:
        raise ValueError("Frozen canonical IDs/categories differ from adopted product snapshot")
    catalog = assemble_catalog(list(products.values()),sources)
    # Source pointers are checked against the already verified in-memory original
    # record, not a fabricated normalized identifier location.
    for alias in catalog["aliases"]:
        value = by_key[alias["source"]["source_key"]].raw
        for part in alias["source"]["source_json_pointer"].lstrip("/").split("/"):
            part = part.replace("~1","/").replace("~0","~")
            value = value[int(part)] if isinstance(value,list) else value[part]
        if not isinstance(value,str):
            raise ValueError("Catalog alias source is not original text")
        normalized = normalize_alias(value)
        equal = alias["normalized_alias"] == normalized
        scoped = alias["alias_type"]=="manufacturer_scoped_name" and normalized.endswith(" "+alias["normalized_alias"])
        if not (equal or scoped):
            raise ValueError("Catalog alias differs from original source field")
    catalog["summary"].update({"source_records":len(snapshot.records),"approved_overrides":len(corrections),
                               "mapping_version":MAPPING_VERSION,"canonical_ID_category_reconciliation":True,
                               "all_alias_source_pointers_verified":True})
    return catalog


def _matches(text, catalog):
    normalized = normalize_alias(text)
    positions = defaultdict(list)
    tokens = []
    for hit in re.finditer(r"[\w.-]+",normalized):
        token = hit[0]
        tokens.append(token)
        positions[token].append(hit.start())
    candidates = {}
    for token in set(tokens):
        for alias in catalog["_index"].get(token,[]):
            candidates[alias["alias_id"]] = alias
    found = []
    checked = {}
    for alias in candidates.values():
        needle = alias["normalized_alias"]
        if needle not in checked:
            anchor = _anchor(needle)
            offset = next(hit.start() for hit in re.finditer(r"[\w.-]+",needle) if hit[0]==anchor)
            scan_end = 0
            accepted = False
            for location in positions[anchor]:
                start = location-offset
                if start<scan_end or start<0 or not normalized.startswith(needle,start):
                    continue
                end = start+len(needle)
                if (start and _IDENTITY_WORD_CHAR.fullmatch(normalized[start-1])) or (end<len(normalized) and _IDENTITY_WORD_CHAR.fullmatch(normalized[end])):
                    continue
                # re.finditer advances after every whole-pattern hit, including
                # one subsequently rejected by the protected suffix policy.
                scan_end = end
                if _EXTRA_SUFFIX_AT_POSITION.match(normalized,end):
                    continue
                accepted = True
                break
            checked[needle] = accepted
        if checked[needle]:
            found.append(alias)
    # A short source identifier (e.g. the wrongly broad raw MPN "B550") cannot
    # add every chipset SKU when a longer matching model label is present.
    longer_index = defaultdict(list)
    for other in found:
        scope = other["category"],normalize_alias(other.get("manufacturer_name") or "")
        for token in set(_tokens(other["normalized_alias"])):
            longer_index[(*scope,token)].append(other)
    return sorted([alias for alias in found if not any(
        len(other["normalized_alias"])>len(alias["normalized_alias"])
        and re.search(r"(?<![\w.-])"+re.escape(alias["normalized_alias"])+r"(?![\w.-])",other["normalized_alias"])
        for other in longer_index[(alias["category"],normalize_alias(alias.get("manufacturer_name") or ""),_anchor(alias["normalized_alias"]))])],key=lambda x:x["alias_id"])


def match_document(document, catalog):
    """Identity relationships only; source mentions cannot approve document subject/scope."""
    evidence = document.get("subject_evidence") or []
    if not evidence and document.get("title"):
        evidence = [{"text":document["title"],"basis":"metadata_title",
                     "source_regions":document.get("title_source_regions",[]),"verified_subject":False}]
    matches = {}
    scope_terms = set()
    issues = set()
    doc_brand = document.get("manufacturer_name")
    doc_category = document.get("category")
    for source in evidence:
        value = source.get("text", "")
        if not isinstance(value,str) or not value:
            continue
        regions = source.get("source_regions") or []
        region_verified = bool(regions) and bool(document.get("source_sha256"))
        try:
            for region in regions:
                parsed = SourceRegion.model_validate(region)
                if parsed.source_sha256 != document.get("source_sha256"):
                    region_verified = False
        except (ValueError,TypeError):
            region_verified = False
        verified = source.get("verified_subject") is True and source.get("basis") in TRUSTED_SUBJECT_BASES and region_verified
        for alias in _matches(value,catalog):
            if alias["target_level"] == "scope_term":
                scope_terms.add(alias["alias_text"])
                issues.add("weak_source_identifier_not_product_identity")
                continue
            product = catalog["_by_id"][alias["product_id"]]
            brand = product.get("manufacturer_name")
            if doc_brand and brand and normalize_alias(doc_brand) != normalize_alias(brand):
                continue
            if doc_category and doc_category != product["category"]:
                continue
            protected = product.get("protected_identity") or _protected(product)
            capacities = set()
            multiplier = re.search(r"\b([0-9]+)\s*[x×]\s*([0-9]+(?:\.[0-9]+)?)\s*(gb|tb)\b",normalize_alias(value))
            reverse = re.search(r"\b([0-9]+(?:\.[0-9]+)?)\s*(gb|tb)\s*[x×]\s*([0-9]+)\b",normalize_alias(value))
            module_count = None
            if multiplier and product["category"]=="RAM":
                module_count = int(multiplier[1])
                capacities.add(float(multiplier[1])*float(multiplier[2])*(1000 if multiplier[3]=="tb" else 1))
            elif reverse and product["category"]=="RAM":
                module_count = int(reverse[3])
                capacities.add(float(reverse[1])*int(reverse[3])*(1000 if reverse[2]=="tb" else 1))
            else:
                capacities.update(float(m[0])*(1000 if m[1]=="tb" else 1) for m in re.findall(r"\b([0-9]+(?:\.[0-9]+)?)\s*(gb|tb)\b",normalize_alias(value)))
            if module_count is not None and protected.get("module_count") is not None and module_count != protected["module_count"]:
                issues.add("explicit_module_count_conflict")
                continue
            if len(capacities)==1 and protected.get("capacity_gb") is not None and float(protected["capacity_gb"]) not in capacities:
                issues.add("explicit_capacity_conflict")
                continue
            ddrs = set(re.findall(r"\bddr[3456]\b",normalize_alias(value)))
            if len(ddrs)==1 and protected.get("ram_type") and normalize_alias(protected["ram_type"]) not in ddrs:
                issues.add("explicit_DDR_conflict")
                continue
            brand_in_text = bool(brand and re.search(r"(?<!\w)"+re.escape(normalize_alias(brand))+r"(?!\w)",normalize_alias(value)))
            brand_verified = brand_in_text or (document.get("manufacturer_verified") is True and bool(doc_brand))
            precise = verified and brand_verified and alias["target_level"] == "product" and alias["review_status"] != "ambiguous"
            revision = document.get("pcb_revision")
            labels = set(re.findall(r"\b(?:pcb\s*(?:rev(?:ision)?\.?\s*)?|rev(?:ision)?\.?\s*)([0-9]+(?:\.[0-9a-zx]+)+)",normalize_alias(value)))
            if revision is not None and labels and revision not in labels:
                issues.add("explicit_revision_source_conflict")
                continue
            if revision is None and len(labels)==1:
                revision = next(iter(labels))
            if revision is not None and product.get("pcb_revision") is not None and product["pcb_revision"] != revision:
                issues.add("explicit_pcb_revision_conflict")
                continue
            if revision is not None and product.get("pcb_revision") is None:
                precise = False
                issues.add("pcb_revision_not_verified_against_catalog")
            if len(capacities)>1 or len(ddrs)>1:
                precise = False
                issues.add("multiple_explicit_variant_scope")
            if len(labels)>1:
                precise = False
                issues.add("multiple_explicit_revision_scope")
            status = "ambiguous" if alias["review_status"]=="ambiguous" else "exact" if precise else "range"
            item = {"product_id":product["product_id"],"category":product["category"],"product_name":product["name"],
                    "status":status,"match_level":"exact_model" if precise else alias["target_level"],
                    "alias_id":alias["alias_id"],"alias_text":alias["alias_text"],"source_text":value,
                    "basis":source.get("basis"),"source_regions":source.get("source_regions",[]),
                    "subject_verified":verified,"brand_verified":brand_verified,
                    "pcb_revision":revision,"pcb_revision_verified":revision is not None and revision == product.get("pcb_revision"),
                    "source_revision_labels":sorted(labels),
                    "approved":False,"compatibility_fact":False}
            old = matches.get(product["product_id"])
            ranking = {"ambiguous":0,"range":1,"exact":2}
            if old is None or ranking[status] > ranking[old["status"]]:
                matches[product["product_id"]] = item
    mentions = []
    body = document.get("body_text") or ""
    if body:
        seen = set()
        for alias in _matches(body,catalog):
            if alias["target_level"] == "scope_term":
                continue
            if alias["product_id"] in matches or alias["product_id"] in seen:
                continue
            seen.add(alias["product_id"])
            mentions.append({"product_id":alias["product_id"],"alias_id":alias["alias_id"],"alias_text":alias["alias_text"],
                             "relationship":"mention_only_not_document_subject","approved":False})
    result = sorted(matches.values(),key=lambda x:x["product_id"])
    if any(x["status"]=="ambiguous" for x in result):
        status = "ambiguous"
    elif len(result)==1:
        status = result[0]["status"]
    elif result:
        status = "range"
        issues.add("multiple_explicit_model_subjects_not_single_SKU")
    else:
        status = "topic" if document.get("categories") or document.get("category") or mentions or scope_terms else "unmatched"
    return {"document_id":document.get("document_id"),"document_version":document.get("document_version"),
            "status":status,"matches":result,"mentions":sorted(mentions,key=lambda x:x["product_id"]),
            "scope_terms":sorted(scope_terms),
            "issues":sorted(issues),"dictionary_version":catalog["dictionary_version"],"matcher_version":MATCHER_VERSION,
            "approved":False,"facts_approved":False,"database_imported":False}
