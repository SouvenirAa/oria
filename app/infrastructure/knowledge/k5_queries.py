"""Bounded K5 query variants; translations never grant hardware applicability.

Relationship-bearing sentences are opaque protected spans. This deliberately
forgoes some pivots: lexical counts cannot prove a translated negation or temporal
condition has retained its operands. The original multilingual dense route stays
available when a pivot cannot be validated.
"""
from collections import Counter, defaultdict
import hashlib
import json
import re
import unicodedata


QUERY_POLICY_VERSION = "k5-protected-opaque-relations:v1"
TERM_VERSION = "k5-reviewed-technical-synonyms:v1"
# Search terminology only; none of these records binds products or compatibility.
TECHNICAL_TERMS = (
    ("内存训练", "memory training", "メモリトレーニング"),
    ("内存通道", "memory channel", "メモリチャネル"),
    ("内存插槽", "memory slot", "メモリスロット"),
    ("电源接口", "power connector", "電源コネクタ"),
    ("模组线材", "modular cable", "モジュラーケーブル"),
    ("共享通道", "shared lanes", "共有レーン"),
    ("首次启动", "first boot", "初回起動"),
    ("安全启动", "secure boot", "セキュアブート"),
    ("可调整大小基址寄存器", "Resizable BAR", "Resizable BAR"),
)
_PLACEHOLDER = re.compile(r"__ORIA_P\d+__")
_RELATION = re.compile(
    r"\b(?:not|no|never|cannot|can't|must|should|required|prohibited|forbidden|"
    r"unsupported|incompatible|without|except|unless|only|if|when|before|after|until|"
    r"at\s+least|at\s+most|less\s+than|more\s+than|greater\s+than|"
    r"above|below|higher|lower|earlier|later|prior|between|minimum|maximum)\b|"
    r"[<>≤≥≠]|!=|不|未|仅|只|才[能可]|先|前|后|後|必须|需要|至少|至多|"
    r"大于|小于|超过|低于|高于|等于|介于|之间|最低|最高|否|ない|ません|禁止|のみ|場合|だけ|以降|以上|以下|未満",
    re.I,
)
_SENTENCE = re.compile(r"[^。！？!?;；\n]+[。！？!?;；\n]*")
_SUFFIX = r"(?:ti|super|xt|xtx|x3d|wifi|wi-fi|oc|laptop|mobile|max-q|pro|plus|elite|ultra|ddr[3456]|d[45])"
_ATOMIC = [
    ("model", re.compile(r"\b(?:geforce\s+)?(?:rtx|gtx|rx|arc)\s*[a-z]?\d+[a-z]*(?:\s+" + _SUFFIX + r")*\b", re.I)),
    ("model", re.compile(r"\b(?:(?:intel\s+)?core\s+(?:ultra\s+)?[3579]|(?:amd\s+)?ryzen\s+[3579])\s+\d+[a-z0-9]*\b", re.I)),
    ("version", re.compile(r"\b(?:bios|pcb|rev(?:ision)?)\s*[:=]?\s*[a-z]?\d+(?:\.\d+)*[a-z]?\b", re.I)),
    ("quantity_unit", re.compile(r"\b(?:\d+(?:\.\d+)?\s*(?:[x×*]|条|枚)\s*)?\d+(?:\.\d+)?\s*(?:[kmgt]i?b|[kmgt]?hz|[km]?w|v|mm|cm|mt/s|gb/s)\b", re.I)),
    ("identifier", re.compile(r"\b(?=[a-z0-9._/+\-]*[a-z])(?=[a-z0-9._/+\-]*\d)[a-z0-9]+(?:[._/+\-][a-z0-9]+)*(?:\s+" + _SUFFIX + r")*\b", re.I)),
    ("identifier", re.compile(r"\b(?=[a-z0-9._/+\-]*[a-z])(?=[a-z0-9._/+\-]*\d)[a-z0-9]+(?:[._/+\-][a-z0-9]+)*\b", re.I)),
    ("number", re.compile(r"(?<![a-z0-9])\d+(?:\.\d+)*(?![a-z0-9])", re.I)),
]


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _boundary_pattern(alias):
    return re.compile(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", re.I)


def extract(query, *, include_relations=True):
    """Extract exact spans; relationships/models/quantities outrank code fragments."""
    candidates = []
    if include_relations:
        for match in _SENTENCE.finditer(query):
            if _RELATION.search(match.group()):
                candidates.append((match.start(), match.end(), "opaque_relation"))
    for kind, pattern in _ATOMIC:
        candidates.extend((m.start(), m.end(), kind) for m in pattern.finditer(query))
    selected = []
    # Relations dominate all contained operands. Among atomic spans preserve the
    # longest complete model/version/quantity rather than its component numbers.
    priority = {"opaque_relation": 0, "model": 1, "version": 2,
                "quantity_unit": 3, "identifier": 4, "number": 5}
    for start, end, kind in sorted(candidates, key=lambda x: (priority[x[2]], -(x[1] - x[0]), x[0])):
        if any(start < other[1] and end > other[0] for other in selected):
            continue
        selected.append((start, end, kind))
    return [{"start": start, "end": end, "text": query[start:end], "kind": kind}
            for start, end, kind in sorted(selected)]


def protect(query, approved_aliases=()):
    """Build the only query text to send to a translator; never send gold pivots.

    approved_aliases can be expansion trace dictionaries or exact strings already
    admitted by the caller. Exact source matches supplement regex model spans.
    """
    if _PLACEHOLDER.search(query):
        raise ValueError("reserved_protection_marker_in_original")
    spans = extract(query)
    for alias in approved_aliases:
        values = [alias.get("alias_text"), alias.get("matched_alias")] if isinstance(alias, dict) else [alias]
        for raw in values:
            if not raw:
                continue
            for match in _boundary_pattern(raw).finditer(query):
                overlapping = [p for p in spans if match.start() < p["end"] and match.end() > p["start"]]
                if any(p["kind"] == "opaque_relation" or p["start"] < match.start() or p["end"] > match.end() for p in overlapping):
                    continue
                spans = [p for p in spans if p not in overlapping]
                spans.append({"start": match.start(), "end": match.end(), "text": match.group(), "kind": "approved_alias"})
    spans.sort(key=lambda p: p["start"])
    parts, cursor = [], 0
    for i, span in enumerate(spans):
        span["placeholder"] = f"__ORIA_P{i:03}__"
        parts.extend([query[cursor:span["start"]], span["placeholder"]])
        cursor = span["end"]
    parts.append(query[cursor:])
    masked = "".join(parts)
    free = _PLACEHOLDER.sub("", masked).strip(" \t\r\n.,;!?。！？：:")
    return {"query": query, "masked_query": masked, "protected_spans": spans,
            "protected_sha256": _hash(spans), "query_sha256": _hash(query),
            "policy_version": QUERY_POLICY_VERSION, "translatable": bool(free),
            "relation_policy": "opaque_sentence_not_lexical_count"}


def _atomic_signature(text):
    return Counter(_normal(span["text"]) for span in extract(text, include_relations=False))


def restore_validate(package, response):
    """Restore only exact placeholders; reject unprovable changes and fall back.

    Return `pivot=None` on rejection and `query=original` in every fallback. A
    complete protected-only sentence cannot be advertised as a new English pivot.
    """
    original = package["query"]
    def reject(reason):
        return {"accepted": False, "pivot": None, "query": original,
                "reasons": [reason], "policy_version": QUERY_POLICY_VERSION}
    spans = package["protected_spans"]
    if package.get("protected_sha256") != _hash(spans) or package.get("query_sha256") != _hash(original):
        return reject("protection_package_changed")
    if isinstance(response, dict):
        if response.get("target_language", "en") != "en":
            return reject("unexpected_target_language")
        translated = response.get("translated_query")
    else:
        translated = response
    if not isinstance(translated, str) or not translated.strip():
        return reject("empty_or_nontext_translation")
    expected = [p["placeholder"] for p in spans]
    actual = _PLACEHOLDER.findall(translated)
    if Counter(actual) != Counter(expected):
        return reject("placeholder_missing_duplicate_or_added")
    if actual != expected:
        return reject("protected_operand_order_changed")
    # Unprotected new if/not/before/comparison semantics have no validated source
    # relationship. Refuse rather than accepting equal negation word counts.
    free = _PLACEHOLDER.sub("", translated)
    if _RELATION.search(free):
        return reject("new_or_unverified_relation_outside_protected_span")
    if re.match(r"\s*(?:yes\b|no\b|certainly\b|definitely\b|answer\s*:)", free, re.I):
        return reject("translation_became_an_answer")
    restored = translated
    for span in spans:
        restored = restored.replace(span["placeholder"], span["text"])
    if _atomic_signature(restored) != _atomic_signature(original):
        return reject("model_version_quantity_or_numeric_identity_changed")
    if not package.get("translatable") or _normal(restored) == _normal(original):
        return reject("no_new_pivot")
    return {"accepted": True, "pivot": restored, "query": restored, "reasons": [],
            "policy_version": QUERY_POLICY_VERSION}


def build_alias_index(rows):
    """Read already-loaded catalog alias JSON objects; no fuzzy identities."""
    if isinstance(rows, dict):
        rows = rows.get("rows", list(rows.values()))
    entries, by_product, by_anchor, targets = {}, defaultdict(list), defaultdict(set), defaultdict(set)
    global_targets = defaultdict(set)
    for row in rows:
        if not isinstance(row, dict) or row.get("approval_status") != "approved" or row.get("target_level", "product") != "product":
            continue
        if not row.get("product_id") or not row.get("alias_text"):
            continue
        normalized = _normal(row["alias_text"])
        key = (row.get("category"), row["product_id"])
        alias_id = row.get("alias_id") or _hash([key, normalized])
        entries[alias_id] = {**row, "normalized_alias": normalized}
        by_product[key].append(alias_id)
        targets[(row.get("category"), normalized)].add(row["product_id"])
        global_targets[normalized].add(key)
        words = re.findall(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", normalized)
        anchor = max(words, key=lambda t: (any(c.isdigit() for c in t), len(t), t), default=normalized)
        by_anchor[anchor].add(alias_id)
    return {"entries": entries, "by_product": dict(by_product), "by_anchor": dict(by_anchor),
            "targets": dict(targets), "global_targets": dict(global_targets),
            "kind": "k5-approved-alias-index:v1"}


def expand_approved_aliases(query, catalog_aliases, limit=8, *, category=None):
    """Expand only an unambiguous exact alias to other approved aliases of its SKU.

    Returns trace dictionaries, not extra search routes or compatibility facts.
    A query containing '4070 Ti' cannot bind a shorter '4070' alias.
    """
    if not 0 <= limit <= 8:
        raise ValueError("alias_limit_must_be_between_0_and_8")
    index = catalog_aliases if isinstance(catalog_aliases, dict) and catalog_aliases.get("kind") == "k5-approved-alias-index:v1" else build_alias_index(catalog_aliases)
    normalized = _normal(query)
    candidates = set()
    for anchor in re.findall(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", normalized):
        candidates.update(index["by_anchor"].get(anchor, ()))
    # Rare all-CJK aliases have no ASCII anchor; match their approved full text.
    for anchor, values in index["by_anchor"].items():
        if not re.search(r"[a-z0-9]", anchor) and anchor in normalized:
            candidates.update(values)
    matches = []
    for alias_id in candidates:
        row = index["entries"][alias_id]
        if category is not None and row.get("category") != category:
            continue
        value = row["normalized_alias"]
        bound_targets = index["targets"][(row.get("category"), value)]
        if len(bound_targets) != 1:
            continue
        if category is None and len(index["global_targets"][value]) != 1:
            continue
        for match in _boundary_pattern(value).finditer(normalized):
            if re.match(r"\s+(?:" + _SUFFIX + r")\b", normalized[match.end():], re.I):
                continue
            if re.match(r"\s+(?:\d+(?:\.\d+)?\s*(?:[kmgt]i?b)|pcb\b|rev(?:ision)?\b)", normalized[match.end():], re.I):
                continue
            matches.append((match.start(), match.end(), alias_id))
    selected, covered = [], []
    for start, end, alias_id in sorted(matches, key=lambda x: (-(x[1] - x[0]), x[0], x[2])):
        if any(start < b and end > a for a, b in covered):
            continue
        selected.append(index["entries"][alias_id])
        covered.append((start, end))
    output, seen = [], set()
    for matched in selected:
        key = (matched.get("category"), matched["product_id"])
        for alias_id in sorted(index["by_product"][key]):
            row = index["entries"][alias_id]
            value = row["normalized_alias"]
            if value in seen or value == matched["normalized_alias"]:
                continue
            if len(index["targets"][(row.get("category"), value)]) != 1:
                continue
            seen.add(value)
            output.append({"alias_text": row["alias_text"], "product_id": row["product_id"],
                           "category": row.get("category"), "alias_id": alias_id,
                           "matched_alias": matched["alias_text"],
                           "dictionary_version": row.get("dictionary_version"),
                           "approval_status": "approved", "compatibility_approved": False})
            if len(output) == limit:
                return output
    return output if limit else []


def technical_term_variant(query, target_language="en"):
    if target_language not in {"en", "zh-Hans"}:
        raise ValueError("unsupported_term_variant_language")
    column = 1 if target_language == "en" else 0
    additions = []
    normalized = _normal(query)
    for expressions in TECHNICAL_TERMS:
        if any(_normal(term) in normalized for term in expressions) and _normal(expressions[column]) not in normalized:
            additions.append(expressions[column])
    return query + " " + " ".join(dict.fromkeys(additions)) if additions else None


def build_query_variants(query, pivot=None, term_variant=None, aliases=()):
    """The caller must pass only a validated pivot; variants never add RRF routes."""
    variants, seen = [], set()
    for value in [query, pivot, term_variant]:
        if value and _normal(value) not in seen:
            variants.append(value)
            seen.add(_normal(value))
    if any(isinstance(a, dict) and a.get("approval_status") != "approved" for a in aliases):
        raise ValueError("unapproved_alias_trace")
    alias_values = list(dict.fromkeys(a["alias_text"] if isinstance(a, dict) else a for a in aliases))
    if len(alias_values) > 8:
        raise ValueError("too_many_aliases")
    return {"variants": variants, "aliases": alias_values,
            "lexical_queries": [" ".join([value, *alias_values]) for value in variants],
            "policy_version": QUERY_POLICY_VERSION, "term_version": TERM_VERSION,
            "lexical_total_weight": 0.5, "maximum_natural_variants": 3}
