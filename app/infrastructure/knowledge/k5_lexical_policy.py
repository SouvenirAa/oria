"""Offline, bounded lexical expansion from a frozen approved dictionary.

This produces search hints, never a product identity or compatibility approval.
Original queries remain byte-for-byte intact. Variants share one BM25 route.
"""
from collections import defaultdict
import hashlib
import json
import re

from .k5_retrieval import normalize_text, merge_lexical
from .k5_queries import extract


POLICY_VERSION = "k5-approved-layered-append:v2"
_PLACEHOLDERS = {"n/a", "na", "null", "none", "unknown", "tbd", "-", "--"}
_START = re.compile(r"[a-z0-9]+")
_NEXT_SUFFIX = re.compile(
    r"^\s+(?:ti|super|xt|xtx|x3d|laptop|mobile|max-q|wifi|wi-fi|oc|pro|plus|elite|ultra|d[45]|ddr[3456])\b")


def _protected_specs(text):
    result = defaultdict(set)
    for span in extract(text, include_relations=False):
        if span["kind"] in {"quantity_unit", "version"}:
            result[span["kind"]].add(re.sub(r"\s+", "", _normal(span["text"])))
    result["ddr_generation"] = {"ddr" + s[-1] for s in re.findall(r"\b(?:ddr[3456]|d[45])\b", _normal(text))}
    return result


def _normal(text):
    return " ".join(normalize_text(text).split())


def _matches(text, expression, *, protect_suffix=False):
    """ASCII codes have boundaries; CJK names can touch CJK prose."""
    cursor = 0
    while True:
        start = text.find(expression, cursor)
        if start < 0:
            return
        end = start + len(expression)
        left = start == 0 or not (expression[0].isascii() and expression[0].isalnum()
                                 and text[start - 1].isascii() and text[start - 1].isalnum())
        right = end == len(text) or not (expression[-1].isascii() and expression[-1].isalnum()
                                        and text[end].isascii() and text[end].isalnum())
        # A base GPU/model alias must not become an identity hint for its suffix variant.
        suffix = protect_suffix and expression[-1].isascii() and expression[-1].isalnum() and _NEXT_SUFFIX.match(text[end:])
        if left and right and not suffix:
            yield start, end
        cursor = end


class ApprovedAliasPolicy:
    """Load already-verified rows; do not discover, approve or query external state.

    Shared expression keys remain ambiguous even if an earlier row is approved.
    Scope is part of the group identity; callers may supply a known category to
    narrow candidates. No category is inferred from a retrieval score.
    """

    def __init__(self, manufacturer_rows=(), product_rows=(), terminology_rows=()):
        self.groups, self.entries = defaultdict(list), defaultdict(list)
        self.starts, self.non_ascii = defaultdict(set), set()
        identity_rows = []
        for layer, rows, target_field in (
            ("manufacturer", manufacturer_rows, "manufacturer_id"),
            ("product", product_rows, "product_id"),
            ("terminology", terminology_rows, "concept_id"),
        ):
            for row in rows:
                raw = row.get("alias_text") or row.get("term_text")
                target = row.get(target_field)
                if row.get("status") != "approved" or not raw or not target:
                    continue
                key = _normal(raw)
                if key in _PLACEHOLDERS or not any(c.isalnum() for c in key):
                    continue
                scope = row.get("scope_key", "")
                entry = dict(layer=layer, target_id=target, scope_key=scope,
                             alias_text=raw, key=key, row_id=row["id"])
                group = (layer, target, scope)
                self.groups[group].append(entry)
                self.entries[(layer, key)].append(entry)
                identity_rows.append(entry)
                match = _START.match(key)
                if match:
                    self.starts[match.group()].add((layer, key))
                else:
                    self.non_ascii.add((layer, key))
        for group in self.groups.values():
            group.sort(key=lambda r: (r["key"], r["row_id"]))
        identity_rows.sort(key=lambda r: (r["layer"], r["row_id"]))
        raw_identity = json.dumps(identity_rows, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode()
        self.identity = dict(policy_version=POLICY_VERSION, approved_rows=len(identity_rows),
                             dictionary_sha256=hashlib.sha256(raw_identity).hexdigest(),
                             maximum_expansions=8, rewrite="append_only", online=False,
                             exact_identity_approved=False)

    def expand(self, query, limit=8, *, scope_key=None):
        if not isinstance(query, str) or not 0 <= limit <= 8:
            raise ValueError("Text query and expansion budget 0..8 required")
        normalized = _normal(query)
        candidates = set(self.non_ascii)
        for match in re.finditer(r"(?<![a-z0-9])[a-z0-9]+", normalized):
            candidates.update(self.starts.get(match.group(), ()))
        matched = []
        for layer, key in candidates:
            positions = list(_matches(normalized, key, protect_suffix=layer == "product"))
            if positions:
                matched.append((layer, key, positions))
        trace, ambiguous, additions, occupied = [], [], [], defaultdict(list)
        query_specs = _protected_specs(query)
        # Longer names are considered first; deterministic tie order is frozen.
        for layer, key, positions in sorted(matched, key=lambda x: (-len(x[1]), x[0], x[1])):
            rows = self.entries[(layer, key)]
            if scope_key is not None and layer != "manufacturer":
                rows = [r for r in rows if r["scope_key"] == scope_key]
            if layer == "terminology" and key == "training" and scope_key != "memory":
                rows = [r for r in rows if r["scope_key"] != "memory" or
                        re.search(r"\b(?:memory|ddr[3456]|dimm|ram)\b|内存|記憶體|メモリ", normalized)]
            targets = sorted({r["target_id"] for r in rows})
            if not targets:
                continue
            if layer != "manufacturer":
                positions = [(a, b) for a, b in positions if not any(a < y and b > x for x, y in occupied[layer])]
                if not positions:
                    continue
                occupied[layer].extend(positions)
            observation = dict(layer=layer, matched_alias=key, normalized_positions=positions,
                               target_ids=targets, row_ids=sorted(r["row_id"] for r in rows),
                               exact_identity_approved=False)
            if len(targets) != 1:
                observation["status"] = "ambiguous"
                ambiguous.append(observation)
                trace.append(observation)
                continue
            observation["status"] = "search_hint_only"
            trace.append(observation)
            groups = {(r["layer"], r["target_id"], r["scope_key"]) for r in rows}
            for group in sorted(groups):
                for alternate in self.groups[group]:
                    if not list(_matches(normalized, alternate["key"])):
                        specs = _protected_specs(alternate["alias_text"])
                        if any(query_specs[k] and specs[k] and not specs[k].issubset(query_specs[k])
                               for k in ("quantity_unit", "version", "ddr_generation")):
                            continue
                        additions.append(alternate)
        lexical_queries, seen = [query], set()
        selected = []
        for alternate in additions:
            if alternate["key"] in seen:
                continue
            seen.add(alternate["key"])
            if len(selected) < limit:
                lexical_queries.append(query + "\n" + alternate["alias_text"])
                selected.append(dict(alternate))
        return dict(lexical_queries=lexical_queries, trace=trace, ambiguous=ambiguous,
                    additions=selected, limit=limit, policy_version=POLICY_VERSION,
                    translation_status="not_called", exact_identity_approved=False)

    def search(self, index, query, limit=100, *, canonical=None, scope_key=None):
        expansion = self.expand(query, scope_key=scope_key)
        ranking = merge_lexical([index.search(q, limit=limit) for q in expansion["lexical_queries"]],
                                limit=limit, canonical=canonical)
        return ranking, expansion
