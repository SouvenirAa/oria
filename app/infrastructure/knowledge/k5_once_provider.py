"""Single-attempt model calls for the explicitly resumed K5 acceptance batch.

The historical provider and archived request identities remain unchanged.
"""
import asyncio
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import time
import uuid

import httpx

from .k5_providers import OfficialClient, ProviderFailure, provider_usage


class AcceptanceClient(OfficialClient):
    """Same embedding/rerank protocol, but no hidden paid retry."""

    async def request(self, path, payload, *, stage, timeout=None, service_base=None):
        timeout = self.timeout if timeout is None else timeout
        base = service_base or self.base_url
        if httpx.URL(base).host != httpx.URL(self.base_url).host:
            raise ValueError("Configured model host must not change")
        request = {"url": base + path, "payload": payload}
        encoded = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        key = hashlib.sha256(encoded).hexdigest()
        cached = self.cache / (key + ".json.gz")
        if cached.exists():
            record = json.loads(gzip.decompress(cached.read_bytes()))
            if record["request"] != request:
                raise ProviderFailure("cache_request_envelope_mismatch")
            self.cache_hits += 1
            return record["response"], {"cache_hit": True, "cache_key": key, "request_sent": False,
                "original_request_seconds": record["invocation"]["seconds"], "new_usage": None}
        authorization = json.loads((self.batch / "metadata/model-call-authorization.json").read_text(encoding="utf-8"))
        if authorization.get("explicit_resumption") is not True:
            raise ProviderFailure("new_batch_explicit_authorization_required")
        budget_path = self.batch / "metadata/model-call-budget.json"
        budgets = json.loads(budget_path.read_text(encoding="utf-8"))["max_new_requests"]
        maximum = budgets.get(stage, 0)
        secret = self.api_key.get_secret_value().strip() if self.api_key else ""
        if not secret:
            raise ProviderFailure("missing_independent_model_key")
        queued = time.perf_counter()
        async with self.semaphore:
            self._check_call_pause()
            if self.fatal_error:
                raise ProviderFailure(self.fatal_error)
            # Synchronous check + started record precede any network await. This
            # runner uses one process; each sent/cancelled attempt stays counted.
            sent = 0
            for ledger in self.ledger.parent.glob("*.jsonl"):
                for line in ledger.open(encoding="utf-8"):
                    row = json.loads(line)
                    if row.get("stage") == stage and row.get("status") == "started":
                        sent += 1
            if sent >= maximum:
                raise ProviderFailure("batch_request_budget_exhausted:" + stage)
            started = time.perf_counter()
            row = {"invocation_id": str(uuid.uuid4()), "stage": stage, "service": self.service,
                "model_requested": payload["model"], "started_at": datetime.now(timezone.utc).isoformat(),
                "status": "started", "request_sent": True, "attempt": 1, "input_sha256": key,
                "usage": None, "usage_status": "unknown", "actual_charge_minor": None,
                "queue_seconds": started-queued, "request_timeout_seconds": timeout,
                "ledger_scope": "isolated_K5_acceptance_file_not_PG"}
            if self.service == "rerank":
                row.update(active_profile=self.settings.rerank_active_profile,
                           provider=self.settings.rerank_provider)
            self._write(row)
            result = None
            try:
                async with asyncio.timeout(timeout):
                    response = await self.http.post(base + path, headers={"Authorization": "Bearer " + secret},
                        json=payload, timeout=httpx.Timeout(timeout, connect=(self.settings.rerank_connect_timeout_seconds
                                                                           if self.service == "rerank" else min(5, timeout))))
                result = response.json()
                usage = provider_usage(result)
                row["rate_limit_headers"] = {k: v for k, v in response.headers.items()
                    if k.lower().startswith(("x-ratelimit-", "ratelimit-")) or k.lower() == "retry-after"}
                row.update(http_status=response.status_code, request_id=result.get("request_id") or result.get("id")
                           or response.headers.get("x-request-id") or response.headers.get("x-siliconcloud-trace-id"), usage=usage,
                           usage_status="reported" if usage is not None else "unknown", model_returned=result.get("model"))
                if isinstance(result.get("meta"), dict):
                    row["provider_usage_metadata"] = result["meta"]
                if response.status_code != 200 or result.get("code") or result.get("error"):
                    error = result.get("error") or {}
                    code = result.get("code") or (error.get("code") if isinstance(error, dict) else None) or ("HTTP_" + str(response.status_code))
                    row.update(status="failed", error_code=str(code))
                    if response.status_code in (401, 402, 403) or any(v in str(code).lower() for v in ("arrear", "unpurchased", "balance")):
                        self.fatal_error = str(code)
                    raise ProviderFailure(str(code))
                row["status"] = "succeeded"
                row["seconds"] = time.perf_counter()-started
                self._write(row)
                cached.write_bytes(gzip.compress(json.dumps({"request": request, "response": result, "invocation": row}, ensure_ascii=False).encode()))
                self.calls += 1
                return result, {"cache_hit": False, "cache_key": key, "request_sent": True,
                                "seconds": row["seconds"], "usage": row["usage"],
                                "rate_limit_headers": row["rate_limit_headers"]}
            except asyncio.CancelledError:
                row.update(status="cancelled", error_code="CancelledError", seconds=time.perf_counter()-started)
                self._write(row)
                raise
            except (httpx.HTTPError, TimeoutError, ValueError, ProviderFailure) as error:
                row.update(status="failed", error_code=row.get("error_code", type(error).__name__),
                           seconds=time.perf_counter()-started)
                self._write(row)
                errors = self.batch / "raw/api-errors"
                errors.mkdir(parents=True, exist_ok=True)
                (errors / (row["invocation_id"] + ".json.gz")).write_bytes(gzip.compress(json.dumps(
                    {"request": request, "response": result, "invocation": row}, ensure_ascii=False).encode()))
                raise ProviderFailure(row["error_code"], trace={"request_sent": True, "seconds": row["seconds"],
                    "usage": row["usage"], "http_status": row.get("http_status"),
                    "rate_limit_headers": row.get("rate_limit_headers", {})}) from error
