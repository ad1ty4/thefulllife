"""Tracing: the span tree for a chat turn, the flush before the response ends, no message
content in spans, and SigV4 signing of exports to X-Ray."""

import pytest
import requests
from app.core import tracing
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from tests.conftest import FakeClaude, text_turn, use_fake
from tests.test_chat_stream import client, stream  # noqa: F401  (fixture)

_exporter = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(_exporter))
trace.set_tracer_provider(_provider)  # once per process; later calls are ignored


@pytest.fixture
def spans(monkeypatch):
    monkeypatch.setattr(tracing, "_provider", _provider)
    _exporter.clear()
    yield _exporter
    _exporter.clear()


def test_chat_turn_span_tree(client, monkeypatch, spans):  # noqa: F811
    secret = "my private worry about work"
    use_fake(monkeypatch, FakeClaude([text_turn("I hear you.")], title="Work"))
    stream(client, {"message": secret})

    by_name = {s.name: s for s in spans.get_finished_spans()}
    server = by_name["POST /api/chat"]
    turn = by_name["agent.turn"]
    route = by_name["model.route deep"]
    chat = next(s for n, s in by_name.items() if n.startswith("chat "))

    assert server.parent is None
    assert turn.parent is not None and turn.parent.span_id == server.context.span_id
    assert route.parent is not None and route.parent.span_id == turn.context.span_id
    assert chat.parent is not None and chat.parent.span_id == route.context.span_id
    assert {s.context.trace_id for s in by_name.values()} == {server.context.trace_id}

    assert server.attributes["http.route"] == "/api/chat"
    assert server.attributes["http.response.status_code"] == 200
    assert turn.attributes["humsafar.outcome"] == "success"
    assert route.attributes["humsafar.served_by"].startswith("anthropic:")
    assert chat.attributes["gen_ai.provider.name"] == "anthropic"

    # Never the person's words or the model's reply.
    for s in spans.get_finished_spans():
        values = " ".join(str(v) for v in (s.attributes or {}).values())
        assert secret not in values and "I hear you" not in values, s.name


def test_server_span_ends_before_the_response_does(client, monkeypatch, spans):  # noqa: F811
    use_fake(monkeypatch, FakeClaude([text_turn("Hi")]))
    r = client.post("/api/chat", json={"message": "hello"})
    assert r.status_code == 200
    # The span was ended and flushed before the last body message went out, so it is already
    # exported by the time the client has the whole response.
    assert "POST /api/chat" in [s.name for s in spans.get_finished_spans()]


def test_health_is_not_traced(client, spans):  # noqa: F811
    client.get("/api/health")
    assert spans.get_finished_spans() == ()


def test_xray_exports_are_signed(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    req = requests.Request(
        "POST",
        "https://xray.ap-southeast-2.amazonaws.com/v1/traces",
        data=b"\x0a\x00",
        headers={"Content-Type": "application/x-protobuf"},
        auth=tracing._SigV4("ap-southeast-2"),
    ).prepare()
    auth = str(req.headers["Authorization"])
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/ap-southeast-2/xray/aws4_request" in auth
    assert "X-Amz-Date" in req.headers


# ---- @traced ----


@pytest.mark.anyio
async def test_traced_coroutine_names_span_from_arguments(spans):
    @tracing.traced(lambda x: f"double {x}", attributes=lambda x: {"x": x})
    async def double(x: int) -> int:
        assert trace.get_current_span().is_recording()
        return x * 2

    assert await double(21) == 42
    (span,) = spans.get_finished_spans()
    assert span.name == "double 21" and span.attributes == {"x": 21}


@pytest.mark.anyio
async def test_traced_generator_span_lasts_until_the_last_item(spans):
    @tracing.traced("gen")
    async def gen():
        for i in range(3):
            yield i

    seen = []
    async for i in gen():
        seen.append(i)
        assert spans.get_finished_spans() == ()  # still open between items
    assert seen == [0, 1, 2]
    assert [s.name for s in spans.get_finished_spans()] == ["gen"]


@pytest.mark.anyio
async def test_traced_generator_cleanup_runs_inside_the_span(spans):
    cleaned_up_in_span = []

    @tracing.traced("gen")
    async def gen():
        try:
            yield 1
            yield 2
        finally:
            cleaned_up_in_span.append(trace.get_current_span().is_recording())

    items = gen()
    assert await anext(items) == 1
    await items.aclose()  # the caller stops early (e.g. the client disconnected)
    assert cleaned_up_in_span == [True]
    assert [s.name for s in spans.get_finished_spans()] == ["gen"]


@pytest.mark.anyio
async def test_traced_records_errors(spans):
    @tracing.traced("boom")
    async def boom():
        raise ValueError("bad")

    with pytest.raises(ValueError):
        await boom()
    (span,) = spans.get_finished_spans()
    assert span.status.status_code.name == "ERROR"
    assert [e.name for e in span.events] == ["exception"]


def test_traced_refuses_sync_functions():
    with pytest.raises(TypeError):

        @tracing.traced("sync")
        def sync():  # pyright: ignore[reportUnusedFunction]
            return 1
