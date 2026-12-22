"""Deterministic K5 lexical retrieval, fusion and evaluation; no service or DB calls.

These scores describe textual relevance, never hardware compatibility or performance.
The caller supplies one frozen, qualified corpus and resolves source permissions.
"""
from collections import Counter, defaultdict
import hashlib
import heapq
import json
import math
import random
import re
import statistics
import unicodedata


TOKENIZER_VERSION = "k5-nfkc-protected-cjk-bigram:v1"
_WORD = re.compile(r"[a-z0-9]+(?:[-._/+][a-z0-9]+)*", re.I)
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff]+")
_PROTECTED = [
    re.compile(r"\b(?:rtx|gtx|rx|arc)\s+[a-z]?\d+[a-z]*(?:\s+(?:ti|super|xt|xtx|laptop|mobile))*(?!\w)", re.I),
    re.compile(r"\b(?:ryzen\s+[3579]|core\s+[3579]|core\s+ultra\s+[3579])\s+\d+[a-z0-9]*(?!\w)", re.I),
    re.compile(r"\b(?:bios|pcb|rev(?:ision)?)\s*[:=]?\s*[a-z]?\d+(?:\.\d+)*[a-z]?\b", re.I),
    re.compile(r"\b(?:\d+(?:\.\d+)?\s*[x×]\s*)?\d+(?:\.\d+)?\s*(?:[kmgt]i?b|[kmgt]?hz|[km]?w|v|mm|cm|mt/s|gb/s)\b", re.I),
]


def normalize_text(text):
    return unicodedata.normalize("NFKC", text).casefold().translate(
        str.maketrans({"‐": "-", "‑": "-", "–": "-", "−": "-", "—": "-"})
    )


def tokenizer_identity(terms=()):
    """Freeze terms as well as code version; the same projection serves both sides."""
    terms = sorted({normalize_text(t) for t in terms if t})
    payload = {"version": TOKENIZER_VERSION, "terms": terms, "stopwords": []}
    payload["sha256"] = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return payload


def tokenize(text, terms=()):
    """Preserve complete ASCII codes and suffixes, plus CJK unigrams/bigrams.

    Compound model, BIOS/PCB and value/unit tokens supplement individual words.
    This is a lexical projection, not an exact-product identity approval.
    """
    text = normalize_text(text)
    tokens = _WORD.findall(text)
    existing = set(tokens)
    for pattern in _PROTECTED:
        for match in pattern.finditer(text):
            token = " ".join(match.group().split())
            if token not in existing:
                tokens.append(token)
    for run in _CJK.findall(text):
        tokens.extend(run)
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    tokens.extend(re.findall(r"<=|>=|!=|[<>≤≥≠]", text))
    for term in sorted({normalize_text(t) for t in terms if t}):
        # Terms are supplied from an approved, frozen vocabulary, not inferred aliases.
        if term not in existing:
            tokens.extend([term] * text.count(term))
    return tokens


class BM25Index:
    """Inverted BM25 over a supplied immutable knowledge generation."""

    def __init__(self, documents, *, terms=(), k1=1.2, b=0.75):
        if not math.isfinite(k1) or k1 <= 0 or not math.isfinite(b) or not 0 <= b <= 1:
            raise ValueError("Invalid BM25 parameters")
        self.k1, self.b = k1, b
        self.terms = tuple(terms)
        self.identity = tokenizer_identity(self.terms)
        self.ids, self.canonical, self.lengths = [], {}, []
        self.postings = defaultdict(list)
        for index, doc in enumerate(documents):
            chunk_id = doc["chunk_id"]
            if chunk_id in self.canonical:
                raise ValueError("Duplicate chunk_id")
            self.ids.append(chunk_id)
            self.canonical[chunk_id] = doc.get("canonical_evidence_id") or chunk_id
            counts = Counter(tokenize(doc["embedding_text"], self.terms))
            self.lengths.append(sum(counts.values()))
            for token, frequency in counts.items():
                self.postings[token].append((index, frequency))
        self.average_length = statistics.fmean(self.lengths) if self.lengths else 0.0
        count = len(self.ids)
        self.idf = {
            token: math.log1p((count - len(posting) + 0.5) / (len(posting) + 0.5))
            for token, posting in self.postings.items()
        }
        self.norm = [
            k1 * (1 - b + b * length / self.average_length) if self.average_length else k1
            for length in self.lengths
        ]

    def search(self, query, limit=100):
        if limit < 0:
            raise ValueError("Negative limit")
        scores = defaultdict(float)
        for term in sorted(set(tokenize(query, self.terms))):
            for index, frequency in self.postings.get(term, ()):
                scores[index] += self.idf[term] * frequency * (self.k1 + 1) / (
                    frequency + self.norm[index]
                )
        # Select one representative per original evidence before applying Top-K.
        best = {}
        for index, score in scores.items():
            chunk_id = self.ids[index]
            canonical = self.canonical[chunk_id]
            value = (chunk_id, score)
            if canonical not in best or (-score, chunk_id) < (-best[canonical][1], best[canonical][0]):
                best[canonical] = value
        return heapq.nsmallest(limit, best.values(), key=lambda x: (-x[1], x[0]))


def _unique_ranking(ranking, canonical=None):
    seen = set()
    for chunk_id, score in ranking:
        key = canonical.get(chunk_id, chunk_id) if canonical else chunk_id
        if key not in seen:
            seen.add(key)
            yield key, chunk_id, score


def merge_lexical(routes, limit=100, *, canonical=None, exact_ids=()):
    """Best-rank merging; variants share one lexical budget, never extra votes.

    Routes are in original-query, pivot, optional-term order. Ties prefer the
    original route, an exact identity hit, then stable ID. Output score is the
    reciprocal best rank, not a sum of incomparable BM25 scores.
    """
    if limit < 0:
        raise ValueError("Negative limit")
    exact = set(exact_ids)
    best = {}
    for priority, ranking in enumerate(routes):
        for rank, (key, chunk_id, _) in enumerate(_unique_ranking(ranking, canonical), 1):
            value = (rank, priority, chunk_id not in exact, chunk_id)
            if key not in best or value < best[key]:
                best[key] = value
    selected = heapq.nsmallest(limit, best.values())
    return [(value[3], 1.0 / value[0]) for value in selected]


def weighted_rrf(dense, lexical, limit=100, *, k=60, dense_weight=0.5,
                 lexical_weight=0.5, canonical=None):
    """Fuse deduplicated route ranks. Missing routes contribute exactly zero."""
    if limit < 0 or not math.isfinite(k) or k < 0:
        raise ValueError("Invalid RRF limit or k")
    scores, representatives = defaultdict(float), {}
    for ranking, weight in [(dense, dense_weight), (lexical, lexical_weight)]:
        if not math.isfinite(weight) or weight < 0:
            raise ValueError("Invalid RRF weight")
        for rank, (key, chunk_id, _) in enumerate(_unique_ranking(ranking, canonical), 1):
            scores[key] += weight / (k + rank)
            representatives[key] = min(chunk_id, representatives.get(key, chunk_id))
    selected = heapq.nsmallest(limit, scores, key=lambda key: (-scores[key], key))
    return [(representatives[key], scores[key]) for key in selected]


def validate_rerank(candidate_ids, results):
    """Validate provider index/ID closure and scores; return scored original IDs."""
    if len(candidate_ids) > 40 or len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("Rerank candidates must be at most 40 unique IDs")
    valid_ids, seen, ranked = set(candidate_ids), set(), []
    positions = {chunk_id: index for index, chunk_id in enumerate(candidate_ids)}
    for result in results:
        index = result.get("index")
        if index is not None:
            if type(index) is not int or not 0 <= index < len(candidate_ids):
                raise ValueError("Rerank index outside candidate set")
            chunk_id = candidate_ids[index]
            if result.get("id", chunk_id) != chunk_id:
                raise ValueError("Rerank ID/index disagree")
        else:
            chunk_id = result.get("id")
        score = result.get("relevance_score", result.get("score"))
        if chunk_id not in valid_ids or chunk_id in seen:
            raise ValueError("Rerank ID outside candidate set or duplicate")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
            raise ValueError("Rerank score must be finite numeric")
        seen.add(chunk_id)
        ranked.append((chunk_id, float(score)))
    if candidate_ids and not ranked:
        raise ValueError("Empty rerank response")
    return sorted(ranked, key=lambda x: (-x[1], positions[x[0]]))


def rerank_or_fallback(candidates, results=None, *, error=None, elapsed_ms=0,
                       timeout_ms=1500):
    """Project a completed bounded call; the HTTP caller must enforce its deadline."""
    reason = None
    if error is not None:
        reason = "provider_error"
    elif not math.isfinite(elapsed_ms) or elapsed_ms < 0 or elapsed_ms >= timeout_ms:
        reason = "timeout"
    elif len(candidates) > 40:
        reason = "oversize"
    if reason is None:
        try:
            ranked = validate_rerank([x[0] for x in candidates], results or [])
        except (ValueError, TypeError, AttributeError):
            reason = "invalid_response"
    if reason is not None:
        return {"ranking": list(candidates), "degraded": True, "reason": reason}
    # A top_n response reorders its returned prefix; unreturned candidates retain
    # their RRF ordering and scores, not an invented reranker score.
    selected = {chunk_id for chunk_id, _ in ranked}
    return {"ranking": ranked + [x for x in candidates if x[0] not in selected],
            "degraded": False, "reason": None}


def retrieval_metrics(ranked_ids, qrels, *, recall_k=20, ndcg_k=10):
    """Unjudged IDs score zero. No-answer cases stay outside recall/MRR/nDCG."""
    if recall_k < 1 or ndcg_k < 1 or any(type(v) is not int or not 0 <= v <= 3 for v in qrels.values()):
        raise ValueError("Invalid metric limits or relevance grades")
    relevant = {key for key, grade in qrels.items() if grade >= 2}
    if not relevant:
        return {"answerable": False, "recall": None, "mrr": None, "ndcg": None}
    unique = list(dict.fromkeys(ranked_ids))
    recall = len(set(unique[:recall_k]) & relevant) / len(relevant)
    mrr = next((1.0 / rank for rank, key in enumerate(unique, 1) if key in relevant), 0.0)
    dcg = sum((2 ** qrels.get(key, 0) - 1) / math.log2(rank + 1)
              for rank, key in enumerate(unique[:ndcg_k], 1))
    ideal = sum((2 ** grade - 1) / math.log2(rank + 1)
                for rank, grade in enumerate(sorted(qrels.values(), reverse=True)[:ndcg_k], 1))
    return {"answerable": True, "recall": recall, "mrr": mrr, "ndcg": dcg / ideal}


def paired_bootstrap(rows, *, samples=2000, seed=0, confidence=0.95):
    """Cluster paired (before, after) observations by base_intent_id, not language.

    Missing paired measurements are excluded explicitly; each remaining base
    intent receives equal weight even if a direction has fewer observations.
    """
    if samples < 1 or not 0 < confidence < 1:
        raise ValueError("Invalid bootstrap parameters")
    groups = defaultdict(list)
    for row in rows:
        before, after = row["before"], row["after"]
        if before is None or after is None:
            continue
        if not math.isfinite(before) or not math.isfinite(after):
            raise ValueError("Non-finite paired observation")
        groups[row["base_intent_id"]].append(after - before)
    differences = [statistics.fmean(groups[key]) for key in sorted(groups)]
    count = len(differences)
    if not count:
        return {"n_intents": 0, "delta": None, "ci_low": None, "ci_high": None}
    rng = random.Random(seed)
    distribution = sorted(statistics.fmean(rng.choices(differences, k=count)) for _ in range(samples))
    tail = (1 - confidence) / 2
    return {"n_intents": count, "delta": statistics.fmean(differences),
            "ci_low": distribution[int(tail * (samples - 1))],
            "ci_high": distribution[math.ceil((1 - tail) * (samples - 1))],
            "samples": samples, "seed": seed, "confidence": confidence}
