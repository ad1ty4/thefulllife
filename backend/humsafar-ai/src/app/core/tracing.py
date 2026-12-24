"""Tracing: OpenTelemetry spans sent to AWS X-Ray (CloudWatch Transaction Search).

On Lambda, spans go to X-Ray's OTLP endpoint, signed with the function's own credentials.
Elsewhere tracing is off unless OTEL_EXPORTER_OTLP_TRACES_ENDPOINT names a collector (for
example a local Jaeger), and the spans in the code cost nothing. OTEL_SDK_DISABLED=true turns
it off everywhere.

Lambda freezes the process as soon as the response ends, so spans can't wait for a background
export: TraceMiddleware ends the request span and flushes before the response's last message.

Never put message text, prompts or model output in a span: IDs, counts and timings only.
"""

import asyncio
import functools
import inspect
import logging
import os
from collections.abc import Callable, Mapping
from contextlib import aclosing
from typing import Any, TypeVar, cast
from urllib.parse import urlparse

import boto3
import requests
import requests.auth
from anthropic import OpenTelemetryOptions
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
from opentelemetry.sdk.extension.aws.trace import AwsXRayIdGenerator
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.util.types import AttributeValue

from app import config

log = logging.getLogger(__name__)

tracer = trace.get_tracer("humsafar")

_provider: TracerProvider | None = None

# The Anthropic SDK makes its own span per API call (tokens, request ID, timings). Given in code,
# this option wins over ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE, so no environment variable
# can make it record prompts or replies.
ANTHROPIC_SDK_TELEMETRY: OpenTelemetryOptions = {
    "traces": {"content_mode": "metadata_only"}
}

# Requests the Lambda Web Adapter makes to check the app is up: not worth a trace each.
_UNTRACED_PATHS = {"/api/health"}


class _SigV4(requests.auth.AuthBase):
    """Signs each export request for X-Ray with the current AWS credentials."""

    def __init__(self, region: str):
        self._region = region
        self._credentials = boto3.Session().get_credentials()

    def __call__(self, r):
        if self._credentials is None:
            raise RuntimeError("no AWS credentials to sign trace exports with")
        signed = AWSRequest(
            method=r.method,
            url=r.url,
            data=r.body,
            headers={"Content-Type": r.headers.get("Content-Type", "")},
        )
        SigV4Auth(
            self._credentials.get_frozen_credentials(), "xray", self._region
        ).add_auth(signed)
        r.headers.update(dict(signed.headers))
        return r


def _endpoint() -> str:
    if os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
        return ""
    explicit = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
    if explicit:
        return explicit
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return f"https://xray.{config.AWS_REGION}.amazonaws.com/v1/traces"
    return ""


def setup() -> None:
    """Start exporting spans, if this environment exports any. Call once at startup."""
    global _provider
    endpoint = _endpoint()
    if not endpoint or _provider is not None:
        return
    session = None
    host = urlparse(endpoint).hostname or ""
    if host.startswith("xray.") and host.endswith(".amazonaws.com"):
        session = requests.Session()
        session.auth = _SigV4(host.split(".")[1])
    _provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": "humsafar-ai",
                "cloud.provider": "aws",
                "cloud.region": config.AWS_REGION,
                "faas.name": os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "local"),
            }
        ),
        id_generator=AwsXRayIdGenerator(),  # IDs X-Ray accepts
    )
    _provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, session=session))
    )
    trace.set_tracer_provider(_provider)
    BotocoreInstrumentor().instrument()  # DynamoDB, STS and Bedrock calls become spans
    log.info("tracing to %s", endpoint)


F = TypeVar("F", bound=Callable[..., Any])


def traced(
    name: str | Callable[..., str],
    *,
    kind: SpanKind = SpanKind.INTERNAL,
    attributes: Callable[..., Mapping[str, AttributeValue]] | None = None,
) -> Callable[[F], F]:
    """Run an async function, or an async generator, inside a span.

    `name` and `attributes` may be callables: they receive the function's own arguments, for
    spans named after them (`lambda self, request: f"model.route {request.tier}"`). The body
    reaches the span with `trace.get_current_span()`. For a generator the span stays open
    until it finishes, not just to its first item; an exception that leaves the function is
    recorded on the span.
    """

    def start(args: tuple, kwargs: dict):
        return tracer.start_as_current_span(
            name(*args, **kwargs) if callable(name) else name,
            kind=kind,
            attributes=attributes(*args, **kwargs) if attributes else None,
        )

    def decorate(fn: F) -> F:
        if inspect.isasyncgenfunction(fn):

            @functools.wraps(fn)
            async def generator(*args, **kwargs):
                with start(args, kwargs):
                    # aclosing: if the caller stops early, the inner generator's cleanup still
                    # runs inside the span.
                    async with aclosing(fn(*args, **kwargs)) as items:
                        async for item in items:
                            yield item

            return cast(F, generator)

        if not inspect.iscoroutinefunction(fn):
            raise TypeError(f"@traced needs an async function: {fn.__qualname__}")

        @functools.wraps(fn)
        async def coroutine(*args, **kwargs):
            with start(args, kwargs):
                return await fn(*args, **kwargs)

        return cast(F, coroutine)

    return decorate


def _flush() -> None:
    if _provider is not None:
        _provider.force_flush(timeout_millis=2000)


def xray_trace_id() -> str:
    """The current trace's ID in X-Ray's form (1-xxxxxxxx-yyyy...), or "" outside a span."""
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return ""
    h = f"{ctx.trace_id:032x}"
    return f"1-{h[:8]}-{h[8:]}"


class TraceIdLogFilter(logging.Filter):
    """Adds the X-Ray trace ID to each log record (as %(trace)s), to find a log line's trace."""

    def filter(self, record: logging.LogRecord) -> bool:
        trace_id = xray_trace_id()
        record.trace = f" trace={trace_id}" if trace_id else ""
        return True


class TraceMiddleware:
    """ASGI middleware: one server span per request, ended and flushed before the response's
    last message so Lambda can't freeze the process with spans still unsent."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            _provider is None
            or scope["type"] != "http"
            or scope["path"] in _UNTRACED_PATHS
        ):
            await self.app(scope, receive, send)
            return

        span = tracer.start_span(
            f"{scope['method']} {scope['path']}", kind=SpanKind.SERVER
        )
        span.set_attribute("http.request.method", scope["method"])
        span.set_attribute("url.path", scope["path"])
        ended = False

        async def end() -> None:
            nonlocal ended
            if ended:
                return
            ended = True
            route = getattr(scope.get("route"), "path", None)
            if route:  # e.g. /api/conversations/{conversation_id}, not the raw path
                span.update_name(f"{scope['method']} {route}")
                span.set_attribute("http.route", route)
            span.end()
            await asyncio.to_thread(_flush)

        async def traced_send(message):
            if message["type"] == "http.response.start":
                status = message["status"]
                span.set_attribute("http.response.status_code", status)
                if status >= 500:
                    span.set_status(Status(StatusCode.ERROR))
            elif message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                await end()
            await send(message)

        try:
            with trace.use_span(span, end_on_exit=False):
                await self.app(scope, receive, traced_send)
        except BaseException as e:
            if not ended:
                span.record_exception(e)
                span.set_status(Status(StatusCode.ERROR, type(e).__name__))
            raise
        finally:
            await end()
