"""Server-owned W3C parent persisted separately from Agent/authority data.

Never extract browser headers, baggage or arbitrary tracestate here. Only a
strict traceparent made from the current SDK span may cross a durable queue.
"""
from contextlib import contextmanager
import re

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Link
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

KEY = '_oria_trace'
_FORMAT = re.compile(r'00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})\Z')
_PROPAGATOR = TraceContextTextMapPropagator()


def tracer():
    return trace.get_tracer('oria.runtime.propagation', 'm8-v1')


def valid_parent(value):
    if not isinstance(value, str): return None
    match = _FORMAT.fullmatch(value)
    return value if match and int(match[1], 16) and int(match[2], 16) else None


def current_parent():
    carrier = {}
    _PROPAGATOR.inject(carrier)
    return valid_parent(carrier.get('traceparent'))


def carrier(checkpoint):
    raw = (checkpoint or {}).get(KEY) or {}
    if not isinstance(raw, dict): return {}
    return {key: valid for key in ('parent', 'last_attempt', 'link')
            if (valid := valid_parent(raw.get(key)))}


def public_checkpoint(checkpoint):
    return {key: value for key, value in (checkpoint or {}).items() if key != KEY}


def preserve_trace(previous, checkpoint):
    result = public_checkpoint(checkpoint)
    if value := carrier(previous): result[KEY] = value
    return result


def attempt_checkpoint(previous):
    result = preserve_trace(previous, previous)
    if value := current_parent(): result.setdefault(KEY, {})['last_attempt'] = value
    return result


def new_run_checkpoint(checkpoint=None, *, linked_checkpoint=None):
    result = public_checkpoint(checkpoint)
    source = carrier(linked_checkpoint) if linked_checkpoint is not None else {}
    link = source.get('last_attempt') or source.get('parent')
    active = trace.get_current_span().get_span_context()
    # A programmatic continuation may be invoked while the old Context is still
    # attached. Do not make the new cancellation domain a child of that trace.
    fresh = bool(link and active.is_valid and active.trace_id == trace.get_current_span(_context(link)).get_span_context().trace_id)
    with tracer().start_as_current_span('oria.run.enqueue', context=Context() if fresh else None,
            record_exception=False, set_status_on_exception=False):
        if parent := current_parent(): result[KEY] = {'parent': parent}
    if link: result.setdefault(KEY, {})['link'] = link
    return result


def _context(value):
    return _PROPAGATOR.extract({'traceparent': value}, context=Context()) if value else Context()


@contextmanager
def execution_span(name, run, *, attributes=None):
    value = carrier(run.get('checkpoint'))
    links = []
    if link := value.get('link'):
        context = trace.get_current_span(_context(link)).get_span_context()
        if context.is_valid: links.append(Link(context))
    fields = {'oria.run.id': str(run['id'])}
    if run.get('attempt_id'): fields['oria.attempt.id'] = str(run['attempt_id'])
    fields.update(attributes or {})
    with tracer().start_as_current_span(name, context=_context(value.get('parent')), links=links,
            attributes=fields, record_exception=False, set_status_on_exception=False) as span:
        yield span
