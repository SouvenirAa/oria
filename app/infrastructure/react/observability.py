"""Use the existing OTel provider, with no raw prompts or hidden reasoning."""
from opentelemetry import trace


def tracer():
    return trace.get_tracer('oria.agent','m6-v1')
