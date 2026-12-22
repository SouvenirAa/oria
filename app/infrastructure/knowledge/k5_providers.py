"""Explicit official K5 API calls with raw responses and a file invocation ledger.

This ledger is an offline artifact, not a replacement for the planned PG ledger.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import time
import uuid

import httpx

from app.config import Settings, load_settings


INSTRUCTION = "Given a PC hardware question, retrieve applicable product documentation and technical evidence."
BASE_URL = "https://dashscope.aliyuncs.com/api/v1/services"
EMBEDDING_PATH = "/embeddings/text-embedding/text-embedding"
RERANK_PATH = "/rerank/text-rerank/text-rerank"


def provider_usage(result):
    """Normalize reported token fields only; retain the raw response separately."""
    if isinstance(result.get("usage"), dict):
        return result["usage"]
    tokens = (result.get("meta") or {}).get("tokens")
    if not isinstance(tokens, dict):
        tokens = (result.get("meta") or {}).get("billed_units")
    if not isinstance(tokens, dict):
        return None
    usage = {}
    for source, target in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
        value = tokens.get(source)
        if type(value) is int and value >= 0:
            usage[target] = value
    if "prompt_tokens" in usage and "completion_tokens" in usage:
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    return usage or None


def profile_name(settings: Settings, model: str) -> str:
    identity = f"{settings.embedding_base_url.rstrip('/')}|{model}|{settings.embedding_dimension}|protocol-v1"
    return model + "--" + hashlib.sha256(identity.encode()).hexdigest()[:12]


class ProviderFailure(RuntimeError):
    def __init__(self, message, *, trace=None):
        super().__init__(message)
        self.trace = trace or {}


class OfficialClient:
    def __init__(self, batch: Path, *, concurrency: int | None = None, settings: Settings | None = None, service: str = "embedding"):
        self.settings = settings or load_settings()
        if service not in ("embedding", "rerank"):
            raise ValueError("unknown model service")
        if service == "rerank":
            self.settings = self.settings.for_active_rerank()
        self.service = service
        self.base_url = getattr(self.settings, service + "_base_url").rstrip("/")
        self.api_key = getattr(self.settings, service + "_api_key")
        self.timeout = (self.settings.rerank_request_timeout_seconds if service == "rerank"
                        else self.settings.embedding_timeout_seconds)
        self.protocol = "openai-compatible/plain-text-v1" if "/compatible-mode/" in self.base_url else "dashscope-native/role-instruction-v1"
        if service == "rerank" and self.settings.rerank_provider == "siliconflow":
            self.protocol = "siliconflow-rerank/v1"
        concurrency = concurrency or getattr(self.settings, service + "_concurrency")
        self.batch = batch
        self.cache = batch / "raw/api"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.ledger = batch / "metadata/invocations" / (str(os.getpid()) + ".jsonl")
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.semaphore = asyncio.Semaphore(concurrency)
        http_timeout = (httpx.Timeout(self.timeout, connect=self.settings.rerank_connect_timeout_seconds,
                                      read=self.timeout, write=self.timeout, pool=self.timeout)
                        if service == "rerank" else httpx.Timeout(self.timeout))
        self.http = httpx.AsyncClient(timeout=http_timeout, limits=httpx.Limits(max_connections=concurrency))
        self.calls = 0
        self.cache_hits = 0
        self.rate_lock = asyncio.Lock()
        self.next_request = 0.0
        self.minimum_interval = 0.4 if httpx.URL(self.base_url).host == "dashscope.aliyuncs.com" else 0.9
        self.request_interval = self.minimum_interval
        self.fatal_error = None
        self.embedding_token_ratio = 0.4

    async def close(self):
        await self.http.aclose()

    def _write(self, record):
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")

    def _check_call_pause(self):
        if (self.batch / "metadata/model-calls-paused.json").exists():
            self.fatal_error = "K5_model_calls_paused_for_cost_review"
            raise ProviderFailure(self.fatal_error)

    async def request(self, path: str, payload: dict, *, stage: str, timeout: float | None = None, service_base: str | None = None):
        timeout = self.timeout if timeout is None else timeout
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("positive finite request timeout required")
        base = service_base or self.base_url
        if httpx.URL(base).host != httpx.URL(self.base_url).host:
            raise ValueError("service endpoint must remain on the configured host")
        encoded = json.dumps({"url": base + path, "payload": payload}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        key = hashlib.sha256(encoded).hexdigest()
        cached = self.cache / (key + ".json.gz")
        if cached.exists():
            record = json.loads(gzip.decompress(cached.read_bytes()))
            self.cache_hits += 1
            return record["response"], {"cache_hit": True, "cache_key": key, "seconds": 0.0,
                                         "original_request_seconds": record.get("invocation", {}).get("seconds")}
        self._check_call_pause()
        if self.fatal_error:
            raise ProviderFailure(self.fatal_error)
        secret = self.api_key
        token = secret.get_secret_value().strip() if secret else ""
        if not token:
            raise ProviderFailure("ORIA_" + self.service.upper() + "_API_KEY is not configured in Oria .env")
        last = None
        queued_at = time.perf_counter()
        # A sent rerank request is never automatically replayed after a timeout,
        # cancellation, HTTP error or unknown server-side charge.
        for attempt in range(1, 2 if self.service == "rerank" else 9):
            async with self.semaphore:
                if self.fatal_error:
                    raise ProviderFailure(self.fatal_error)
                inputs = payload.get("input", [])
                texts = inputs.get("texts", []) if isinstance(inputs, dict) else inputs
                input_bytes = sum(len(t.encode("utf-8")) for t in texts) if stage.startswith("embedding") and isinstance(texts, list) else 0
                if stage == "rerank" and payload["model"] == "qwen3.7-text-rerank":
                    input_bytes = sum(len(t.encode("utf-8")) for t in inputs["documents"]) + len(inputs["query"].encode("utf-8"))*len(inputs["documents"])
                token_rate = 120000 if stage == "rerank" else (14500 if payload["model"] == "qwen3.7-text-embedding" else 17000)
                interval = 0.1 if stage == "rerank" and self.request_interval == self.minimum_interval else self.request_interval
                paced_interval = max(interval, input_bytes * self.embedding_token_ratio / token_rate)
                async with self.rate_lock:
                    delay = max(0.0, self.next_request - time.monotonic())
                    if delay:
                        await asyncio.sleep(delay)
                    self.next_request = time.monotonic() + paced_interval
                started = time.perf_counter()
                self._check_call_pause()
                row = dict(invocation_id=str(uuid.uuid4()), stage=stage, model_requested=payload["model"],
                           provider="configured_model_api", deployment_revision=None, api_path=path,
                           input_sha256=key, attempt=attempt, started_at=datetime.now(timezone.utc).isoformat(),
                           cache_hit=False, output_tokens=None, output_usage_status="not_applicable",
                           ledger_scope="offline_K5_file_not_PG", actual_charge_minor=None)
                if self.service == "rerank":
                    row.update(active_profile=self.settings.rerank_active_profile,
                               provider=self.settings.rerank_provider)
                row.update(queue_seconds=started - queued_at, request_sent=True,
                           request_timeout_seconds=timeout,
                           connect_timeout_seconds=self.settings.rerank_connect_timeout_seconds if self.service == "rerank" else None)
                try:
                    phased = (httpx.Timeout(timeout, connect=self.settings.rerank_connect_timeout_seconds,
                                            read=timeout, write=timeout, pool=timeout)
                              if self.service == "rerank" else timeout)
                    # Queue/semaphore/rate pacing has finished. The hard deadline
                    # covers this HTTP operation, including connect, write, pool
                    # and reading its response; per-phase timeouts alone do not.
                    async with asyncio.timeout(timeout if self.service == "rerank" else None):
                        response = await self.http.post(base + path, headers={"Authorization": "Bearer " + token}, json=payload, timeout=phased)
                    row["http_status"] = response.status_code
                    try:
                        result = response.json()
                    except ValueError:
                        result = {"code": "NON_JSON_RESPONSE", "content_type": response.headers.get("content-type")}
                    usage = provider_usage(result)
                    row.update(http_status=response.status_code, request_id=result.get("request_id") or result.get("id") or response.headers.get("x-request-id") or response.headers.get("x-siliconcloud-trace-id"),
                               usage=usage, model_returned=result.get("model"),
                               usage_status="reported" if usage is not None else "unknown")
                    if isinstance(result.get("meta"), dict):
                        row["provider_usage_metadata"] = result["meta"]
                    if stage == "query_translation":
                        row["output_tokens"] = (result.get("usage") or {}).get("completion_tokens")
                        row["output_usage_status"] = "reported" if row["output_tokens"] is not None else "unknown"
                    elif input_bytes and (result.get("usage") or {}).get("total_tokens"):
                        measured = result["usage"]["total_tokens"] / input_bytes
                        self.embedding_token_ratio = 0.8 * self.embedding_token_ratio + 0.2 * measured
                    if response.status_code != 200 or result.get("code"):
                        error = result.get("error", {})
                        row.update(status="failed", error_code=result.get("code") or error.get("code") or "HTTP_ERROR",
                                   error_message=result.get("message") or error.get("message"))
                        if response.status_code in (401, 403):
                            self.fatal_error = str(row["error_code"])
                        if response.status_code == 429:
                            retry_header = response.headers.get("retry-after", "")
                            cooldown = max(15.0, float(retry_header) if retry_header.replace(".", "", 1).isdigit() else 30.0)
                            self.request_interval = min(4.0, self.request_interval * 1.5)
                            self.next_request = max(self.next_request, time.monotonic() + cooldown)
                            row.update(cooldown_seconds=cooldown, next_interval_seconds=self.request_interval)
                        last = ProviderFailure(str(row["error_code"]))
                    else:
                        row["status"] = "succeeded"
                        row["seconds"] = time.perf_counter() - started
                        self._write(row)
                        cached.write_bytes(gzip.compress(json.dumps({"request": json.loads(encoded), "response": result, "invocation": row}, ensure_ascii=False).encode("utf-8")))
                        self.calls += 1
                        if self.calls % 100 == 0:
                            self.request_interval = max(self.minimum_interval, self.request_interval * 0.9)
                            print(f"API {stage}: {self.calls} new requests, {self.cache_hits} cache hits", flush=True)
                        return result, {"cache_hit": False, "cache_key": key, "seconds": row["seconds"],
                                        "queue_seconds": row["queue_seconds"], "request_sent": True}
                except asyncio.CancelledError:
                    row.update(status="cancelled", error_code="CancelledError", usage=None, usage_status="unknown",
                               seconds=time.perf_counter() - started)
                    self._write(row)
                    raise
                except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                    row.update(status="failed", error_code=type(exc).__name__, usage=None, usage_status="unknown")
                    last = ProviderFailure(type(exc).__name__)
                row["seconds"] = time.perf_counter() - started
                self._write(row)
                last.trace = dict(cache_hit=False, request_sent=True, seconds=row["seconds"],
                                  queue_seconds=row["queue_seconds"], usage_status=row["usage_status"])
            if self.service == "rerank" or row.get("http_status") in (400, 401, 403, 404) or isinstance(last, ProviderFailure) and timeout <= 1.5:
                break
            await asyncio.sleep(min(2 ** attempt, 8))
        raise last

    async def embed(self, texts: list[str], model: str, role: str):
        if self.service != "embedding":
            raise ValueError("Embedding requires the embedding service configuration")
        maximum = 20 if model == "qwen3.7-text-embedding" else 10
        if not 1 <= len(texts) <= maximum or role not in ("query", "document"):
            raise ValueError("embedding batch/role")
        parameters = {"dimension": self.settings.embedding_dimension, "text_type": role, "output_type": "dense"}
        if role == "query":
            parameters["instruct"] = INSTRUCTION
        if self.protocol.startswith("openai-compatible"):
            path = "/embeddings"
            payload = {"model": model, "input": texts, "dimensions": self.settings.embedding_dimension, "encoding_format": "float"}
        else:
            path = EMBEDDING_PATH
            payload = {"model": model, "input": {"texts": texts}, "parameters": parameters}
        result, trace = await self.request(path, payload, stage="embedding_" + role)
        if result.get("model") and result["model"] != model:
            raise ProviderFailure("served_embedding_model_mismatch")
        records = result["data"] if self.protocol.startswith("openai-compatible") else result["output"]["embeddings"]
        rows = sorted(records, key=lambda r: r["text_index"] if "text_index" in r else r["index"])
        indices = [r.get("text_index", r.get("index")) for r in rows]
        vectors = [r["embedding"] for r in rows]
        if indices != list(range(len(texts))) or any(len(v) != 1024 or not all(math.isfinite(n) for n in v) or not any(v) for v in vectors):
            raise ProviderFailure("invalid_embedding_response")
        return vectors, trace

    async def rerank(self, query: str, documents: list[str], *, timeout: float | None = None):
        if self.service != "rerank":
            raise ProviderFailure("Use independent ORIA_RERANK configuration for reranking")
        if not 1 <= len(documents) <= self.settings.rerank_max_candidates:
            raise ValueError("rerank candidate limit")
        if self.protocol == "siliconflow-rerank/v1":
            return await self.request("/rerank", {"model": self.settings.rerank_model,
                "query": query, "documents": documents, "top_n": len(documents),
                "return_documents": False}, stage="rerank", timeout=timeout)
        if self.protocol.startswith("openai-compatible"):
            native_base = str(httpx.URL(self.base_url).copy_with(path="/api/v1/services")).rstrip("/")
            return await self.request(RERANK_PATH, {"model": self.settings.rerank_model, "input": {"query": query, "documents": documents}, "parameters": {"top_n": len(documents), "return_documents": False}}, stage="rerank", timeout=timeout, service_base=native_base)
        return await self.request(RERANK_PATH, {"model": self.settings.rerank_model, "input": {"query": query, "documents": documents}, "parameters": {"top_n": len(documents), "return_documents": False}}, stage="rerank", timeout=timeout)
