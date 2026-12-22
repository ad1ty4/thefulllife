"""Layer 2: model router and adapters (docs/humsafar-architecture.md, Layer 2 and Failure handling)."""

from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest
from app.core.auth import User
from app.modules.agent import humsafar
from app.modules.models import (
    ModelError,
    ModelRequest,
    ModelTurn,
    ModelUnavailable,
    Restarted,
    Served,
    TextDelta,
)
from app.modules.models.adapters import BedrockAdapter, ClaudeAdapter
from app.modules.models.router import ModelRouter, build_router
from app.modules.models.types import Need

from tests.conftest import (
    FakeClaude,
    _Stream,
    assert_well_formed,
    block,
    collect,
    kinds,
    shown_text,
    text_turn,
    turn,
    use_fake,
)

pytestmark = pytest.mark.anyio

ALICE = User("alice")
REQ = httpx2.Request("POST", "https://api.anthropic.com")


def connection_error():
    return anthropic.APIConnectionError(request=REQ)


def bad_request():
    return anthropic.BadRequestError(
        "bad", response=httpx2.Response(400, request=REQ), body=None
    )


class Down(FakeClaude):
    """Fails every streaming call before the first token (non-streaming calls too, when fail_create)."""

    def __init__(self, error=connection_error, fail_create=False):
        super().__init__([])
        self.error = error
        self.beta.messages.stream = self._fail
        if fail_create:
            self.messages.create = self._fail_async

    def _fail(self, **kwargs):
        self.calls.append(kwargs)
        raise self.error()

    async def _fail_async(self, **kwargs):
        self._fail(**kwargs)


def body_dropped():
    # What the real SDK raises when the connection breaks while the body streams: the raw
    # transport error, not APIConnectionError (that wraps only failures before the response).
    return httpx2.RemoteProtocolError(
        "peer closed connection without sending complete message body"
    )


class BreaksAfterText(FakeClaude):
    """Streams some text, then the connection drops."""

    def __init__(self, text, error=body_dropped):
        super().__init__([])
        self.text = text
        self.error = error
        self.beta.messages.stream = self._stream_then_fail

    def _stream_then_fail(self, **kwargs):
        self.calls.append(kwargs)
        text, error = self.text, self.error

        class S(_Stream):
            async def __aiter__(self):
                yield NS(type="text", text=text)
                raise error()

        return S(None)


async def run(store, monkeypatch, fake, bedrock=None, message="hello"):
    use_fake(monkeypatch, fake, bedrock)
    return await collect(humsafar.run(ALICE, None, message, "Alice", store))


def request(**kw):
    return ModelRequest(
        system=[{"text": "sys"}],
        messages=[{"role": "user", "content": "hi"}],
        tier="deep",
        **kw,
    )


async def split(stream) -> tuple[list, ModelTurn]:
    """A router stream's events, and the ModelTurn that ends it."""
    items = await collect(stream)
    assert isinstance(items[-1], ModelTurn)
    return items[:-1], items[-1]


# ---------- failover through the agent ----------


async def test_fails_over_before_first_token_invisibly(store, monkeypatch):
    claude, bedrock = Down(), FakeClaude([text_turn("From Bedrock.")])
    events = await run(store, monkeypatch, claude, bedrock)

    assert_well_formed(events)
    assert "CUSTOM" not in kinds(events)  # nothing shown had to be withdrawn
    assert shown_text(events) == "From Bedrock."
    assert len(claude.calls) == 1 and len(bedrock.calls) == 1

    req = bedrock.calls[0]
    assert req["model"] == "anthropic.claude-opus-5-5"
    assert (
        "fallbacks" not in req and "betas" not in req
    )  # Bedrock: no server-side fallbacks
    assert req["tools"][0]["name"] == "list_conversations"


async def test_fails_over_mid_stream_and_retracts_partial(store, monkeypatch):
    claude, bedrock = (
        BreaksAfterText("Half a tho"),
        FakeClaude([text_turn("A whole thought.")]),
    )
    events = await run(store, monkeypatch, claude, bedrock)

    assert_well_formed(events)
    partial = next(e["messageId"] for e in events if e.get("delta") == "Half a tho")
    assert {
        "type": "CUSTOM",
        "name": "humsafar.retract",
        "value": {"messageId": partial},
    } in events
    assert shown_text(events) == "A whole thought."
    assert (await store.messages("alice", events[0]["threadId"]))[-1][
        "content"
    ] == "A whole thought."
    assert events[-1]["result"]["finish"] == "complete"


async def test_bad_request_is_not_retried_elsewhere(store, monkeypatch):
    claude, bedrock = Down(error=bad_request), FakeClaude([text_turn("never")])
    events = await run(store, monkeypatch, claude, bedrock)
    assert kinds(events) == ["RUN_STARTED", "RUN_ERROR"]
    assert bedrock.calls == []


async def test_all_candidates_down_is_run_error(store, monkeypatch):
    events = await run(store, monkeypatch, Down(), Down())
    assert (
        kinds(events) == ["RUN_STARTED", "RUN_ERROR"]
        and events[-1]["code"] == "unavailable"
    )


async def test_server_side_fallback_mid_stream_is_a_restart(store, monkeypatch):
    # The declining model streamed text, then Anthropic's fallback model took over in the same call.
    fake = FakeClaude(
        [
            turn(
                block("text", text="declined partial"),
                block("fallback"),
                block("text", text="Fallback answer."),
            )
        ]
    )
    events = await run(store, monkeypatch, fake)

    assert_well_formed(events)
    partial = next(
        e["messageId"] for e in events if e.get("delta") == "declined partial"
    )
    assert {
        "type": "CUSTOM",
        "name": "humsafar.retract",
        "value": {"messageId": partial},
    } in events
    assert shown_text(events) == "Fallback answer."
    assert (await store.messages("alice", events[0]["threadId"]))[-1][
        "content"
    ] == "Fallback answer."


# ---------- router policy ----------


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def two_candidate_router(claude, bedrock, clock, **bedrock_kw):
    return ModelRouter(
        {
            "deep": [
                ClaudeAdapter("claude-opus-5-5", client=lambda: claude),
                BedrockAdapter(
                    "anthropic.claude-opus-5-5", client=lambda: bedrock, **bedrock_kw
                ),
            ]
        },
        cooldown=45,
        clock=clock,
    )


async def test_circuit_breaker_skips_failed_candidate_until_cooldown():
    clock = Clock()
    claude = Down()
    bedrock = FakeClaude([text_turn("one"), text_turn("two")])
    router = two_candidate_router(claude, bedrock, clock)

    events, turn1 = await split(router.stream(request()))
    assert [e for e in events if isinstance(e, Served)] == [
        Served("anthropic:claude-opus-5-5"),
        Served("bedrock:anthropic.claude-opus-5-5"),
    ]
    assert turn1.served_by == "bedrock:anthropic.claude-opus-5-5"

    clock.now = 10  # circuit still open: Bedrock is tried first
    assert [a.provider for a in router.candidates(request())] == [
        "bedrock",
        "anthropic",
    ]
    await split(router.stream(request()))
    assert len(claude.calls) == 1

    clock.now = 60  # cooldown over: back to the primary
    assert [a.provider for a in router.candidates(request())] == [
        "anthropic",
        "bedrock",
    ]


async def test_conversation_sticks_to_fallback_until_cooldown():
    clock = Clock()
    router = two_candidate_router(Down(), FakeClaude([text_turn("x")]), clock)
    await split(router.stream(request(sticky_key="c1")))

    router._open_until.clear()  # even with the primary healthy again...
    clock.now = 20
    assert (
        router.candidates(request(sticky_key="c1"))[0].provider == "bedrock"
    )  # ...c1 stays put
    assert router.candidates(request(sticky_key="c2"))[0].provider == "anthropic"
    clock.now = 50
    assert router.candidates(request(sticky_key="c1"))[0].provider == "anthropic"


def test_sensitive_data_only_goes_to_approved_providers():
    router = two_candidate_router(
        FakeClaude([]), FakeClaude([]), Clock(), data_classes=frozenset({"general"})
    )
    assert [a.provider for a in router.candidates(request(data_class="sensitive"))] == [
        "anthropic"
    ]
    assert [a.provider for a in router.candidates(request(data_class="general"))] == [
        "anthropic",
        "bedrock",
    ]


async def test_unmet_needs_mean_no_candidate():
    adapter = ClaudeAdapter("claude-opus-5-5", client=lambda: FakeClaude([]))
    no_vision: frozenset[Need] = frozenset({"tools"})
    adapter.capabilities = no_vision
    router = ModelRouter({"deep": [adapter]})
    with pytest.raises(ModelError):
        await collect(router.stream(request(needs={"vision"})))


async def test_all_down_raises_model_unavailable():
    router = two_candidate_router(Down(), Down(), Clock())
    with pytest.raises(ModelUnavailable):
        await collect(router.stream(request()))


@pytest.mark.parametrize(
    "error",
    [
        body_dropped,
        lambda: httpx2.ReadError("connection reset"),
        lambda: httpx2.ReadTimeout("read timed out"),
        lambda: anthropic.APIStatusError(
            "overloaded", response=httpx2.Response(529, request=REQ), body=None
        ),
    ],
    ids=["dropped", "reset", "read-timeout", "error-event"],
)
async def test_mid_stream_failure_yields_restarted(error):
    clock = Clock()
    claude = BreaksAfterText("par", error=error)
    router = two_candidate_router(claude, FakeClaude([text_turn("full")]), clock)
    events, turn = await split(router.stream(request()))
    deltas = [e for e in events if not isinstance(e, Served)]
    assert deltas == [TextDelta("par"), Restarted("unavailable"), TextDelta("full")]
    assert turn.text == "full"
    assert (
        router.candidates(request())[0].provider == "bedrock"
    )  # circuit opened for the failed candidate


async def test_complete_fails_over_too():
    router = two_candidate_router(
        Down(fail_create=True), FakeClaude([], title="Bedrock title"), Clock()
    )
    turn = await router.complete(request())
    assert turn.text == "Bedrock title" and turn.served_by.startswith("bedrock:")


# ---------- config ----------


def test_build_router_from_config():
    router = build_router(
        {
            "deep": "anthropic:claude-opus-5-5, bedrock:anthropic.claude-opus-5-5",
            "light": "anthropic:claude-haiku-5-5",
        },
        sensitive_providers=["anthropic"],
    )
    deep = router.policy["deep"]
    assert [a.name for a in deep] == [
        "anthropic:claude-opus-5-5",
        "bedrock:anthropic.claude-opus-5-5",
    ]
    assert "sensitive" not in deep[1].data_classes
    light = router.policy["light"][0]
    assert (
        isinstance(light, ClaudeAdapter) and light.refusal_fallback is False
    )  # no fallback on the light tier

    with pytest.raises(ValueError):
        build_router({"deep": "openai:gpt"}, sensitive_providers=[])
    with pytest.raises(ValueError):
        build_router({"deep": "claude-opus-5-5"}, sensitive_providers=[])
    with pytest.raises(ValueError):
        build_router({"huge": "anthropic:claude-opus-5-5"}, sensitive_providers=[])
