"""Explicit, cached offline chat calls. No task is started by configuration."""
import asyncio
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

import httpx

from app.config import Settings, load_settings
from app.infrastructure.knowledge.k5_providers import ProviderFailure


def chat_url(base):
    url = httpx.URL(base)
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise ValueError("chat_base_url_requires_plain_http_endpoint_without_credentials")
    path = url.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return str(url.copy_with(path=path))


class ChatClient:
    def __init__(self, batch: Path, *, service="chat", settings: Settings | None = None):
        if service not in {"chat", "query_translation"}:
            raise ValueError("unknown_chat_service")
        self.settings = settings or load_settings()
        self.service = service
        self.batch = Path(batch)
        self.url = chat_url(getattr(self.settings, service + "_base_url"))
        self.timeout = getattr(self.settings, service + "_request_timeout_seconds")
        self.connect_timeout = getattr(self.settings, service + "_connect_timeout_seconds")
        self.cache = self.batch / "raw/chat-api"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.ledger = self.batch / "metadata/chat-invocations" / (str(os.getpid()) + ".jsonl")
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        concurrency = self.settings.query_translation_concurrency if service == "query_translation" else 1
        self.semaphore = asyncio.Semaphore(concurrency)
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=self.connect_timeout),
                                      limits=httpx.Limits(max_connections=concurrency))
        self.calls = 0
        self.cache_hits = 0
        self.fatal_error = None
        self._locks = {}

    async def close(self):
        await self.http.aclose()

    def _permit(self):
        if (self.batch / "metadata/model-calls-paused.json").exists():
            raise ProviderFailure("model_calls_paused")
        path = self.batch / "metadata/model-call-authorization.json"
        if not path.exists():
            raise ProviderFailure("missing_explicit_batch_authorization")
        auth = json.loads(path.read_text(encoding="utf-8"))
        scope = str(auth.get("scope", "")).lower()
        relevant = ("translation" in scope if self.service == "query_translation" else any(s in scope for s in ("chat", "answer")))
        if auth.get("explicit_resumption") is not True or not relevant:
            raise ProviderFailure("missing_explicit_batch_authorization")
        if self.fatal_error:
            raise ProviderFailure(self.fatal_error)

    def _write(self, row):
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")

    def _check_budget(self, stage):
        path = self.batch / "metadata/model-call-budget.json"
        try:
            budget = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            limit = budget.get("max_new_requests", {}).get(stage, 0)
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
                raise ValueError("invalid_limit")
            started = set()
            for ledger in sorted(self.ledger.parent.glob("*.jsonl")):
                for number, line in enumerate(ledger.read_text(encoding="utf-8").splitlines()):
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    # Old ledger versions only wrote a terminal row with started_at.
                    if row.get("stage") == stage and row.get("request_sent") is True and (
                        row.get("status") == "started" or row.get("started_at")
                    ):
                        started.add(row.get("invocation_id") or (str(ledger), number))
        except (ValueError, TypeError, AttributeError, OSError):
            raise ProviderFailure("invalid_chat_call_budget_or_ledger") from None
        if len(started) >= limit:
            raise ProviderFailure("chat_call_budget_exhausted:" + stage)

    def _payload(self, messages):
        model = getattr(self.settings, self.service + "_model").strip()
        if not model:
            raise ProviderFailure("ORIA_" + self.service.upper() + "_MODEL is required")
        if not messages or any(not isinstance(m, dict) or not m.get("role") for m in messages):
            raise ValueError("nonempty_chat_messages_required")
        payload = {"model": model, "messages": messages, "stream": False}
        for suffix, field in (("temperature", "temperature"), ("max_output_tokens", "max_tokens")):
            value = getattr(self.settings, self.service + "_" + suffix)
            if value != "default":
                payload[field] = value
        thinking = getattr(self.settings, self.service + "_thinking")
        if thinking != "default":
            payload["thinking"] = {"type": thinking}
        return payload

    async def complete(self, messages, *, stage, cache_context=None, enabled_override=False):
        if self.service == "query_translation" and not self.settings.query_translation_enabled and not enabled_override:
            raise ProviderFailure("query_translation_disabled_requires_explicit_override")
        payload = self._payload(messages)
        request = {"url": self.url, "payload": payload, "cache_context": cache_context or {}}
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        secret = getattr(self.settings, self.service + "_api_key")
        token = secret.get_secret_value().strip() if secret else ""
        if token and token in encoded:
            raise ValueError("credentials_must_not_appear_in_chat_input_or_cache_context")
        key = hashlib.sha256(encoded.encode()).hexdigest()
        path = self.cache / (key + ".json.gz")
        async with self._locks.setdefault(key, asyncio.Lock()):
            if path.exists():
                start = time.perf_counter()
                cached = json.loads(gzip.decompress(path.read_bytes()))
                if cached.get("request") != request or cached.get("invocation", {}).get("status") != "succeeded":
                    raise ProviderFailure("chat_cache_envelope_mismatch")
                result = cached.get("response")
                actual_response_sha = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                if actual_response_sha != cached.get("response_sha256"):
                    raise ProviderFailure("chat_cache_response_fingerprint_mismatch")
                self._validate(result)
                self.cache_hits += 1
                return result, {"cache_hit": True, "cache_key": key, "request_sent": False,
                    "seconds": time.perf_counter()-start, "original_request_seconds": cached["invocation"].get("seconds"),
                    "new_usage": None, "usage_charge_status": "reused_not_new_charge",
                    "enabled_override": enabled_override}
            self._permit()
            if not token:
                raise ProviderFailure("ORIA_" + self.service.upper() + "_API_KEY is required")
            queued = time.perf_counter()
            attempts = getattr(self.settings, self.service + "_max_retries") + 1
            for attempt in range(1, attempts + 1):
                async with self.semaphore:
                    self._permit()
                    self._check_budget(stage)
                    start = time.perf_counter()
                    row = {"invocation_id": str(uuid.uuid4()), "service": self.service, "stage": stage,
                        "model_requested": payload["model"], "input_sha256": key, "attempt": attempt,
                        "started_at": datetime.now(timezone.utc).isoformat(), "request_sent": True, "cache_hit": False,
                        "enabled_override": enabled_override, "usage": None, "usage_status": "unknown",
                        "actual_charge_minor": None, "queue_seconds": start-queued,
                        "request_timeout_seconds": self.timeout, "connect_timeout_seconds": self.connect_timeout,
                        "ledger_scope": "offline_K5_file_not_PG"}
                    self._write({**row, "status": "started"})
                    result = None
                    try:
                        async with asyncio.timeout(self.timeout):
                            response = await self.http.post(self.url, headers={"Authorization": "Bearer " + token}, json=payload)
                        row["http_status"] = response.status_code
                        try:
                            result = response.json()
                        except ValueError:
                            raise ProviderFailure("non_json_chat_response") from None
                        # Remote error bodies occasionally echo credentials. Never archive them literally.
                        result = json.loads(json.dumps(result, ensure_ascii=False).replace(token, "[REDACTED]"))
                        if not isinstance(result, dict):
                            raise ProviderFailure("invalid_chat_response_object")
                        row.update(provider_request_id=result.get("id") or response.headers.get("x-request-id"),
                                   model_returned=result.get("model"), usage=result.get("usage"),
                                   usage_status="reported" if result.get("usage") else "unknown")
                        if response.status_code != 200 or result.get("error"):
                            if response.status_code in {401, 402, 403}:
                                self.fatal_error = "chat_authentication_or_balance_failure"
                            raise ProviderFailure("chat_http_" + str(response.status_code))
                        self._validate(result)
                        row.update(status="succeeded", seconds=time.perf_counter()-start)
                        self._write(row)
                        response_sha = hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                        path.write_bytes(gzip.compress(json.dumps({"request": request, "response": result, "response_sha256": response_sha, "invocation": row}, ensure_ascii=False).encode()))
                        self.calls += 1
                        return result, {"cache_hit": False, "cache_key": key, "request_sent": True,
                            "seconds": row["seconds"], "queue_seconds": row["queue_seconds"],
                            "usage": row["usage"], "usage_status": row["usage_status"],
                            "enabled_override": enabled_override}
                    except asyncio.CancelledError:
                        row.update(status="cancelled", error_code="CancelledError", seconds=time.perf_counter()-start)
                        self._write(row)
                        raise
                    except (httpx.HTTPError, TimeoutError, ProviderFailure) as error:
                        row.update(status="failed", error_code=type(error).__name__ if not isinstance(error, ProviderFailure) else str(error),
                                   seconds=time.perf_counter()-start)
                        self._write(row)
                        failures = self.batch / "raw/chat-errors"
                        failures.mkdir(parents=True, exist_ok=True)
                        (failures / (row["invocation_id"] + ".json.gz")).write_bytes(gzip.compress(
                            json.dumps({"request": request, "response": result, "invocation": row}, ensure_ascii=False).encode()))
                        failure = ProviderFailure(row["error_code"], trace={"request_sent": True, "cache_key": key,
                            "seconds": row["seconds"], "usage_status": row["usage_status"]})
                        # Even explicitly configured retries never repeat an ambiguous sent timeout.
                        if isinstance(error, (TimeoutError, httpx.TimeoutException)) or self.fatal_error or attempt == attempts:
                            raise failure from None
            raise ProviderFailure("chat_attempts_exhausted")

    @staticmethod
    def _validate(result):
        if not isinstance(result, dict) or not isinstance(result.get("choices"), list) or not result["choices"]:
            raise ProviderFailure("invalid_chat_choices")
        choice = result["choices"][0]
        if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict) or not isinstance(choice["message"].get("content"), (str, type(None))):
            raise ProviderFailure("invalid_chat_message")
        # finish_reason=length is preserved, not treated as a valid translation here.
