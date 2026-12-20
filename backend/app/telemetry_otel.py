"""OpenTelemetry & OpenInference instrumentation targeting Arize Phoenix (filtering noisy polling spans)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from openinference.semconv.resource import ResourceAttributes
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.sampling import Decision, ParentBased, Sampler, SamplingResult
from opentelemetry.trace import Link, SpanKind
from phoenix.otel import BatchSpanProcessor, TracerProvider, using_session

_tracer_provider = None

POLLING_ROUTES = {
    "/api/dashboard/overview",
    "/api/telephony/status",
    "/api/health",
    "/api/calls/{call_id}",
}
POLLING_SPAN_NAMES = {f"GET {route}" for route in POLLING_ROUTES}
POLLING_CODE_FUNCTIONS = {
    "app.main.health_check",
    "app.api.routes_dashboard.dashboard_overview",
    "app.telephony.exotel_adapter.telephony_status",
    "app.api.routes_calls.get_call",
}


def is_polling_span(name: str, attributes: Mapping[str, Any] | None = None) -> bool:
    """Return True for high-frequency UI polling endpoints so they are never exported to Phoenix."""
    if name in POLLING_SPAN_NAMES:
        return True
    if name.startswith("GET /api/calls/") and name.count("/") == 3:
        return True

    attrs = attributes or {}
    method = str(attrs.get("http.request.method") or attrs.get("http.method") or "").upper()
    route = str(attrs.get("http.route") or "")
    url_path = str(attrs.get("url.path") or attrs.get("http.target") or "").split("?")[0]
    code_fn = str(attrs.get("code.function.name") or attrs.get("code.function") or "")

    if code_fn in POLLING_CODE_FUNCTIONS:
        return True
    if route in POLLING_ROUTES and (not method or method == "GET"):
        return True
    if method == "GET" and url_path in {"/api/dashboard/overview", "/api/telephony/status", "/api/health"}:
        return True
    if method == "GET" and url_path.startswith("/api/calls/") and url_path.count("/") == 3:
        return True
    return False


class _PollingExcludingSampler(Sampler):
    """Drop root polling spans at creation time (so FastAPI child spans inherit DROP via ParentBased)."""

    def should_sample(
        self,
        parent_context: otel_context.Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Mapping[str, Any] | None = None,
        links: Sequence[Link] | None = None,
    ) -> SamplingResult:
        trace_state = None
        if parent_context is not None:
            parent_ctx = trace.get_current_span(parent_context).get_span_context()
            trace_state = parent_ctx.trace_state
        if is_polling_span(name, attributes):
            return SamplingResult(Decision.DROP, {}, trace_state)
        return SamplingResult(Decision.RECORD_AND_SAMPLE, {}, trace_state)

    def get_description(self) -> str:
        return "PollingExcludingSampler"


class FilteringSpanProcessor(SpanProcessor):
    """Delegating SpanProcessor that drops polling spans even if attributes/routes are set late."""

    def __init__(self, delegate: SpanProcessor) -> None:
        self._delegate = delegate

    def on_start(self, span: Span, parent_context: otel_context.Context | None = None) -> None:
        self._delegate.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        if is_polling_span(span.name, span.attributes):
            return
        self._delegate.on_end(span)

    def shutdown(self) -> None:
        self._delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._delegate.force_flush(timeout_millis)


def init_telemetry(collector_endpoint: str, project_name: str, enabled: bool = True):
    """Initialize Phoenix OTLP tracer provider with polling exclusion and auto_instrument=False."""
    global _tracer_provider
    if not enabled or _tracer_provider is not None:
        return _tracer_provider

    endpoint = f"{collector_endpoint.rstrip('/')}/v1/traces"
    try:
        provider = TracerProvider(
            resource=Resource.create({ResourceAttributes.PROJECT_NAME: project_name}),
            sampler=ParentBased(_PollingExcludingSampler()),
            protocol="http/protobuf",
            verbose=False,
        )
        batch_proc = BatchSpanProcessor(endpoint=endpoint, protocol="http/protobuf")
        provider.add_span_processor(FilteringSpanProcessor(batch_proc))
        trace.set_tracer_provider(provider)
        _tracer_provider = provider
    except Exception:
        # Keep app operational even if collector endpoint is temporarily unreachable
        _tracer_provider = trace.get_tracer_provider()
    return _tracer_provider


def get_tracer(name: str = "voiceorder"):
    return trace.get_tracer(name)


def current_trace_id_hex() -> str | None:
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx and ctx.is_valid:
        return format(ctx.trace_id, "032x")
    return None


__all__ = [
    "FilteringSpanProcessor",
    "OpenInferenceSpanKindValues",
    "SpanAttributes",
    "_PollingExcludingSampler",
    "current_trace_id_hex",
    "get_tracer",
    "init_telemetry",
    "is_polling_span",
    "using_session",
]
