"""One process provider; bounded, allowlisted OTLP never controls billing."""
import base64
import hashlib
import hmac
import json
import logging
import re
import threading
import time
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Link, Status, StatusCode

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_provider = None
_settings = None
_exporter = None
_queue_monitor = None
_SAFE_ATTRIBUTES = {
    'gen_ai.request.model', 'gen_ai.response.model', 'gen_ai.provider.name',
    'gen_ai.usage.input_tokens', 'gen_ai.usage.output_tokens',
    'gen_ai.usage.cache_read.input_tokens', 'langfuse.observation.type',
    'langfuse.observation.usage_details', 'langfuse.environment',
    'langfuse.user.id', 'langfuse.session.id',
    'oria.stage', 'oria.route', 'oria.candidate_count', 'oria.run.id',
    'oria.attempt.id', 'oria.operation.id', 'oria.tool.name',
    'oria.call.id', 'oria.call.kind', 'oria.context.kind', 'oria.profile.sha256',
    'oria.usage.completeness', 'oria.cost.amount', 'oria.cost.currency',
    'oria.cost.kind', 'oria.cost.pricing_version', 'oria.adoption.accepted',
}
_SAFE_RESOURCES = {'service.name', 'service.instance.id',
                   'deployment.environment.name', 'oria.project_ref'}
_IDENTIFIER = re.compile(r'^[A-Za-z0-9_.:/-]{1,256}$')


def _safe_attributes(attributes):
    result = {}
    for key, value in (attributes or {}).items():
        if key not in _SAFE_ATTRIBUTES:
            continue
        if key in {'langfuse.user.id', 'langfuse.session.id'} and not re.fullmatch(r'[0-9a-f]{64}', str(value)):
            continue
        if key == 'langfuse.observation.usage_details':
            try:
                usage = json.loads(value)
                if (not isinstance(usage, dict) or not set(usage) <= {'input', 'output', 'input_cached_tokens', 'total'}
                        or any(type(v) is not int or v < 0 for v in usage.values())):
                    continue
                result[key] = json.dumps(usage, separators=(',', ':'))
            except (ValueError, TypeError):
                pass
        elif type(value) in (bool, int):
            result[key] = value
        elif isinstance(value, str) and _IDENTIFIER.fullmatch(value):
            result[key] = value
    return result


def sanitized_span(span):
    """Discard raw events/status messages/unknown attributes before serialization."""
    resources = {k: v for k, v in span.resource.attributes.items() if k in _SAFE_RESOURCES}
    return ReadableSpan(
        name=span.name if re.fullmatch(r'(oria|model|retrieval|build)\.[A-Za-z0-9_.-]+', span.name) else 'oria.redacted',
        context=span.context, parent=span.parent, resource=Resource(resources),
        attributes=_safe_attributes(span.attributes), events=(),
        links=[Link(link.context) for link in span.links], kind=span.kind,
        status=Status(span.status.status_code), start_time=span.start_time,
        end_time=span.end_time, instrumentation_scope=None)


class BoundedOTLPExporter(SpanExporter):
    """HTTP/protobuf, at most two retries within one whole-batch deadline."""

    alert_after_failed_batches = 3
    def __init__(self, settings, *, session=None):
        import requests
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.endpoint = settings.langfuse_base_url.rstrip('/') + '/api/public/otel/v1/traces'
        auth = settings.langfuse_public_key.get_secret_value() + ':' + settings.langfuse_secret_key.get_secret_value()
        self.headers = {'Authorization': 'Basic ' + base64.b64encode(auth.encode()).decode(),
                        'Content-Type': 'application/x-protobuf', 'x-langfuse-ingestion-version': '4'}
        self.timeout = settings.langfuse_export_timeout_seconds
        self.retries = settings.langfuse_export_max_retries
        self.stats = {'exported_spans': 0, 'failed_batches': 0, 'failed_spans': 0}
        self.consecutive_failed_batches = 0
        self.closed = False

    def export(self, spans):
        import requests
        from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
        if self.closed:
            return SpanExportResult.FAILURE
        try:
            data = encode_spans([sanitized_span(span) for span in spans]).SerializeToString()
            deadline = time.monotonic() + self.timeout
            for attempt in range(self.retries + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    response = self.session.post(self.endpoint, data=data, headers=self.headers,
                                                 timeout=remaining, allow_redirects=False)
                    code = response.status_code
                    response.close()
                    if 200 <= code < 300:
                        self.stats['exported_spans'] += len(spans)
                        if self.consecutive_failed_batches >= self.alert_after_failed_batches:
                            logger.warning('LANGFUSE_EXPORT_RECOVERED failed_batches=%d', self.consecutive_failed_batches)
                        self.consecutive_failed_batches = 0
                        return SpanExportResult.SUCCESS
                    if code != 429 and code < 500:
                        break
                except requests.RequestException:
                    pass
                if attempt < self.retries:
                    time.sleep(min(.1 * 2**attempt, max(0, deadline - time.monotonic())))
        except Exception:
            # Never log SDK/provider exception text or request payloads.
            pass
        self.stats['failed_batches'] += 1
        self.stats['failed_spans'] += len(spans)
        self.consecutive_failed_batches += 1
        if self.consecutive_failed_batches == self.alert_after_failed_batches:
            logger.error('LANGFUSE_EXPORT_FAILED consecutive_failed_batches=%d failed_spans_total=%d',
                         self.consecutive_failed_batches, self.stats['failed_spans'])
        return SpanExportResult.FAILURE

    def shutdown(self):
        self.closed = True
        self.session.close()


class ExportQueueMonitor:
    """Report pressure without logging or waiting for the receiver on a request."""

    def __init__(self, batch, capacity):
        self._batch = batch
        self._sdk_metrics = batch._metrics
        self._lock = threading.Lock()
        self.capacity = capacity
        self.peak = 0
        self.submitted = 0
        self.dropped = 0
        self.alerts = 0
        self.recoveries = 0
        self._pending_peak = 0
        self._alert_active = False

    def _observe_depth(self, depth):
        self.peak = max(self.peak, depth)
        if depth * 5 > self.capacity * 4 and not self._alert_active:
            self._pending_peak = max(self._pending_peak, depth)

    def record_submission(self):
        with self._lock:
            self.submitted += 1
            self._observe_depth(len(self._batch._queue))

    def drop_items(self, count, error_type='queue_full'):
        with self._lock:
            self.dropped += count
            if error_type == 'queue_full':
                self._observe_depth(self.capacity)
        self._sdk_metrics.drop_items(count, error_type)

    def finish_items(self, count):
        # The SDK calls this while draining, immediately before the network export.
        with self._lock:
            depth = len(self._batch._queue)
            self._observe_depth(depth)
            alert_depth = self._pending_peak
            self._pending_peak = 0
            if alert_depth:
                self._alert_active = True
                self.alerts += 1
            recovered = self._alert_active and depth * 5 <= self.capacity * 4
            if recovered:
                self._alert_active = False
                self.recoveries += 1
        if alert_depth:
            logger.warning('LANGFUSE_EXPORT_QUEUE_HIGH queue_depth=%d queue_capacity=%d',
                           alert_depth, self.capacity)
        if recovered:
            logger.warning('LANGFUSE_EXPORT_QUEUE_RECOVERED queue_depth=%d queue_capacity=%d',
                           depth, self.capacity)
        self._sdk_metrics.finish_items(count)

    def snapshot(self):
        with self._lock:
            return {
                'queue_capacity': self.capacity,
                'queue_depth': len(self._batch._queue),
                'queue_peak': self.peak,
                'enqueued_spans': self.submitted,
                'dropped_spans': self.dropped,
                'queue_alert_active': self._alert_active or bool(self._pending_peak),
                'queue_alerts': self.alerts,
                'queue_recoveries': self.recoveries,
            }


class MonitoredBatchSpanProcessor(BatchSpanProcessor):
    def __init__(self, exporter, *, max_queue_size, **kwargs):
        super().__init__(exporter, max_queue_size=max_queue_size, **kwargs)
        # The pinned OTel SDK 1.45.1 exposes queue depth and drops only internally.
        batch = self._batch_processor
        self.queue_monitor = ExportQueueMonitor(batch, max_queue_size)
        batch._metrics = self.queue_monitor

    def on_end(self, span):
        if span.context is not None and span.context.trace_flags.sampled:
            super().on_end(span)
            self.queue_monitor.record_submission()


def export_health_snapshot():
    """Local process counters for operational checks. Read after flush for totals."""
    if _queue_monitor is None:
        return None
    return {**_queue_monitor.snapshot(), **_exporter.stats}


def configure(settings):
    global _provider, _settings, _exporter, _queue_monitor
    with _lock:
        if _provider is not None:
            return _provider
        if isinstance(trace.get_tracer_provider(), TracerProvider):
            raise ValueError('Existing tracer provider must be explicitly shared; duplicate provider refused')
        exporter = None
        if settings.langfuse_export_enabled:
            parsed = urlsplit(settings.langfuse_base_url)
            if ((parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1'}))
                    or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise ValueError('Langfuse endpoint must be HTTPS or local development, without credentials/query')
            if not settings.langfuse_public_key or not settings.langfuse_secret_key:
                raise ValueError('Independent Langfuse keys required')
            if not settings.langfuse_hmac_key or len(settings.langfuse_hmac_key.get_secret_value()) < 32:
                raise ValueError('Independent Langfuse HMAC key of at least 32 characters required')
            exporter = BoundedOTLPExporter(settings)
        provider = TracerProvider(resource=Resource({
            'service.name': 'oria', 'service.instance.id': settings.deployment_id,
            'deployment.environment.name': settings.runtime_environment,
            'oria.project_ref': settings.langfuse_project_ref,
        }))
        queue_monitor = None
        if exporter is not None:
            processor = MonitoredBatchSpanProcessor(exporter,
                max_queue_size=settings.langfuse_queue_size, max_export_batch_size=64,
                schedule_delay_millis=settings.langfuse_flush_seconds * 1000,
                export_timeout_millis=settings.langfuse_export_timeout_seconds * 1000)
            provider.add_span_processor(processor)
            queue_monitor = processor.queue_monitor
        trace.set_tracer_provider(provider)
        _provider, _settings, _exporter = provider, settings, exporter
        _queue_monitor = queue_monitor
        return provider


def tracer():
    return trace.get_tracer('oria.retrieval', 'm8-v1')


def current_ids():
    context = trace.get_current_span().get_span_context()
    return (f'{context.trace_id:032x}', f'{context.span_id:016x}') if context.is_valid else (None, None)


def record_call_start(call_id, ctx, purpose, profile):
    """Called only at the durable dispatch gate, never at a cache hit."""
    span = trace.get_current_span()
    span.set_attributes({'oria.call.id': str(call_id), 'oria.call.kind': purpose,
                         'oria.context.kind': ctx.kind, 'oria.profile.sha256': profile,
                         'langfuse.observation.type': 'embedding' if purpose == 'embedding' else 'generation'})
    for source, key in [('run_id', 'oria.run.id'), ('attempt_id', 'oria.attempt.id'), ('operation_id', 'oria.operation.id')]:
        if value := getattr(ctx, source, None):
            span.set_attribute(key, str(value))
    if _settings is not None and _settings.langfuse_hmac_key:
        secret = _settings.langfuse_hmac_key.get_secret_value().encode()
        for source, key in [('user_id', 'langfuse.user.id'), ('conversation_id', 'langfuse.session.id')]:
            if value := getattr(ctx, source, None):
                message = f'{_settings.runtime_environment}:{_settings.langfuse_project_ref}:{source}:{value}'.encode()
                span.set_attribute(key, hmac.new(secret, message, hashlib.sha256).hexdigest())


def record_usage(usage, *, outcome='succeeded', completeness='unknown', cost=None, currency=None, cost_kind='unknown'):
    span = trace.get_current_span()
    values = {key: value for key, value in usage.items()
              if key in {'input_tokens', 'output_tokens', 'cached_input_tokens'} and type(value) is int and value >= 0}
    for source, target in [('input_tokens', 'gen_ai.usage.input_tokens'), ('output_tokens', 'gen_ai.usage.output_tokens'),
                           ('cached_input_tokens', 'gen_ai.usage.cache_read.input_tokens')]:
        if source in values:
            span.set_attribute(target, values[source])
    # Langfuse flat buckets are exclusive; PG input is inclusive.
    buckets = {}
    if 'input_tokens' in values:
        cached = values.get('cached_input_tokens', 0)
        if cached <= values['input_tokens']:
            buckets['input'] = values['input_tokens'] - cached
            if 'cached_input_tokens' in values:
                buckets['input_cached_tokens'] = cached
    if 'output_tokens' in values:
        buckets['output'] = values['output_tokens']
    if buckets:
        span.set_attribute('langfuse.observation.usage_details', json.dumps(buckets, separators=(',', ':')))
    span.set_attribute('oria.usage.completeness', completeness)
    if cost is not None and currency:
        # LF cost_details is USD. Preserve CNY only as explicit metadata.
        span.set_attributes({'oria.cost.amount': str(cost), 'oria.cost.currency': currency, 'oria.cost.kind': cost_kind})
    if outcome in {'failed', 'cancelled', 'unknown'}:
        span.set_status(Status(StatusCode.ERROR))
