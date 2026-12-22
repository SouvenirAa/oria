"""Recover exact-input embeddings from read-only K5 request caches.

Batch size is not an embedding identity. Host, endpoint, model, dimension and
encoding protocol are. No text normalization or vector averaging is performed.
"""
from __future__ import annotations

from collections import Counter
import gzip
import hashlib
import json
import math
from pathlib import Path
from urllib.parse import urlsplit
import zlib

import numpy as np


COMPATIBLE = "openai-compatible/plain-text-v1"
NATIVE = "dashscope-native/role-instruction-v1"
QUERY_INSTRUCTION = "Given a PC hardware question, retrieve applicable product documentation and technical evidence."
NATIVE_PATH = "/embeddings/text-embedding/text-embedding"
RTOL = 1e-5
ATOL = 1e-7


class _InvalidCache(ValueError):
    pass


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise _InvalidCache(reason)


def _validate(record: dict, *, endpoint: str, model: str, dimension: int,
              role: str, protocol: str) -> tuple[list[str], np.ndarray, str]:
    _require(isinstance(record, dict), "invalid_record")
    request, response, invocation = (record.get(k) for k in ("request", "response", "invocation"))
    _require(all(isinstance(x, dict) for x in (request, response, invocation)), "missing_request_response_invocation")
    _require(request.get("url") == endpoint, "endpoint_mismatch")
    payload = request.get("payload")
    _require(isinstance(payload, dict) and payload.get("model") == model, "requested_model_mismatch")
    _require(invocation.get("status") == "succeeded", "invocation_not_succeeded")
    http_status = invocation.get("http_status")
    _require(type(http_status) is int and 200 <= http_status < 300, "http_not_successful")
    _require(not response.get("error") and not response.get("code"), "response_error")
    _require(all(value in (None, model) for value in
                 (response.get("model"), invocation.get("model_requested"), invocation.get("model_returned"))),
             "served_model_mismatch")
    if protocol == COMPATIBLE:
        _require(set(payload) == {"model", "input", "dimensions", "encoding_format"}, "compatible_parameter_mismatch")
        _require(type(payload.get("dimensions")) is int and payload["dimensions"] == dimension,
                 "dimension_mismatch")
        _require(payload.get("encoding_format") == "float", "encoding_format_mismatch")
        texts = payload.get("input")
        texts = [texts] if isinstance(texts, str) else texts
        embeddings, index_key = response.get("data"), "index"
    else:
        _require(set(payload) == {"model", "input", "parameters"}, "native_parameter_mismatch")
        params = payload.get("parameters")
        _require(isinstance(params, dict), "native_parameter_mismatch")
        expected = {"dimension": dimension, "text_type": role, "output_type": "dense"}
        if role == "query":
            expected["instruct"] = QUERY_INSTRUCTION
        _require(params == expected and type(params.get("dimension")) is int, "native_role_or_instruction_mismatch")
        inputs = payload.get("input")
        _require(isinstance(inputs, dict) and set(inputs) == {"texts"}, "native_input_mismatch")
        texts = inputs["texts"]
        output = response.get("output")
        _require(isinstance(output, dict), "missing_native_output")
        embeddings, index_key = output.get("embeddings"), "text_index"
    _require(isinstance(texts, list) and bool(texts) and all(isinstance(t, str) for t in texts), "invalid_text_inputs")
    _require(isinstance(embeddings, list) and len(embeddings) == len(texts), "response_count_mismatch")
    vectors = []
    for index, item in enumerate(embeddings):
        _require(isinstance(item, dict) and type(item.get(index_key)) is int and item[index_key] == index,
                 "invalid_or_unordered_indices")
        vector = item.get("embedding")
        _require(isinstance(vector, list) and len(vector) == dimension, "vector_dimension_mismatch")
        _require(all(type(x) in (int, float) and math.isfinite(x) for x in vector), "nonfinite_or_nonnumeric_vector")
        _require(any(x != 0 for x in vector), "zero_vector")
        vectors.append(vector)
    array = np.asarray(vectors, dtype=np.float32)
    _require(bool(np.isfinite(array).all()) and bool(np.any(array != 0, axis=1).all()), "invalid_float32_vector")
    encoded = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    key = hashlib.sha256(encoded).hexdigest()
    _require(invocation.get("input_sha256") in (None, key), "request_fingerprint_mismatch")
    return texts, array, key


def recover_vectors(cache_dir: Path | str, texts: list[str], *, base_url: str,
                    model: str, dimension: int, role: str,
                    protocol: str) -> tuple[np.ndarray, np.ndarray, dict]:
    """Return float32 NxD vectors (zero for misses), a boolean mask and provenance.

    Native query instructions are fixed by the named protocol above. Compatible
    plain-text inputs are symmetric, so document/query stage names do not block
    exact-text reuse. Any inconsistent valid vector for a text rejects that text.
    """
    if protocol not in (COMPATIBLE, NATIVE) or role not in ("query", "document"):
        raise ValueError("unsupported embedding protocol or role")
    if type(dimension) is not int or dimension <= 0 or not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
        raise ValueError("invalid dimension or texts")
    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("base URL must have a host and no credentials, query or fragment")
    endpoint = base_url.rstrip("/") + ("/embeddings" if protocol == COMPATIBLE else NATIVE_PATH)
    wanted = {hashlib.sha256(t.encode("utf-8")).hexdigest() for t in texts}
    found: dict[str, tuple[np.ndarray, dict]] = {}
    conflicts: dict[str, list[dict]] = {}
    rejected, reasons, consistent_duplicates = [], Counter(), 0
    files = sorted(Path(cache_dir).glob("*.json.gz"))
    accepted_files = 0
    for path in files:
        try:
            record = json.loads(gzip.decompress(path.read_bytes()))
            inputs, vectors, key = _validate(record, endpoint=endpoint, model=model,
                                            dimension=dimension, role=role, protocol=protocol)
            _require(path.name == key + ".json.gz", "cache_filename_fingerprint_mismatch")
        except (OSError, EOFError, zlib.error, UnicodeError, json.JSONDecodeError, _InvalidCache, OverflowError, TypeError) as exc:
            reason = str(exc) if isinstance(exc, _InvalidCache) else "unreadable_or_invalid_cache"
            reasons[reason] += 1
            rejected.append({"source_file": str(path.resolve()), "reason": reason})
            continue
        accepted_files += 1
        for index, (text, vector) in enumerate(zip(inputs, vectors, strict=True)):
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if sha not in wanted:
                continue
            trace = {"input_sha256": sha, "source_file": str(path.resolve()),
                     "source_request_cache_key": key, "source_input_index": index}
            if sha in conflicts:
                conflicts[sha].append(trace)
            elif sha not in found:
                found[sha] = (vector, trace)
            elif np.allclose(found[sha][0], vector, rtol=RTOL, atol=ATOL):
                consistent_duplicates += 1
            else:
                conflicts[sha] = [found.pop(sha)[1], trace]
    matrix = np.zeros((len(texts), dimension), dtype=np.float32)
    mask = np.zeros(len(texts), dtype=bool)
    reused = []
    for index, text in enumerate(texts):
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if sha in found:
            matrix[index], trace = found[sha]
            mask[index] = True
            reused.append({"requested_index": index, **trace})
    report = {"requested": len(texts), "recovered": int(mask.sum()), "missing": int((~mask).sum()),
              "files_scanned": len(files), "files_accepted": accepted_files,
              "files_rejected": len(rejected), "rejection_reasons": dict(reasons), "rejected_files": rejected,
              "reused": reused, "conflicting_texts": conflicts, "consistent_duplicate_vectors": consistent_duplicates,
              "selection_policy": "lexicographically_first_valid_cache_filename; conflicts_rejected; never_average",
              "comparison_tolerance": {"rtol": RTOL, "atol": ATOL},
              "identity": {"endpoint_sha256": hashlib.sha256(endpoint.encode("utf-8")).hexdigest(),
                           "model": model, "dimension": dimension, "protocol": protocol,
                           "role": "symmetric_plain_text" if protocol == COMPATIBLE else role},
              "cache_writes": 0, "api_calls": 0}
    return matrix, mask, report
