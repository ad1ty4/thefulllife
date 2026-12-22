"""Shared fixtures: an in-memory DynamoDB table (moto) and fake Anthropic clients.

Async tests use the anyio pytest plugin (installed with Starlette): mark them with
`pytest.mark.anyio`; the `anyio_backend` fixture below runs them on asyncio.
"""

import copy
import os

os.environ.setdefault("AWS_DEFAULT_REGION", "ap-southeast-2")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

from types import SimpleNamespace as NS
from typing import Any

import boto3
import pytest
from app.modules.conversations.store import Store
from moto import mock_aws


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def store():
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="ap-southeast-2").create_table(
            TableName="humsafar-test",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield Store(table)


async def collect(stream) -> list:
    """All items of an async generator, as a list."""
    return [item async for item in stream]


# ---------- fake Anthropic client ----------


def block(type_, **kw):
    return NS(type=type_, **kw)


def turn(*blocks, stop="end_turn"):
    """One scripted model response: its content blocks and stop reason."""
    return NS(content=list(blocks), stop_reason=stop, stop_details=None)


def text_turn(*chunks):
    return turn(*[block("text", text=c) for c in chunks])


def tool_turn(name, args, lead_text=None, tool_id="t1"):
    blocks = [block("thinking", thinking="")]
    if lead_text:
        blocks.append(block("text", text=lead_text))
    blocks.append(block("tool_use", id=tool_id, name=name, input=args))
    return turn(*blocks, stop="tool_use")


class _Stream:
    """Stands in for the SDK's async message stream: `async with`, `async for`, get_final_message()."""

    def __init__(self, final):
        self.final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def __aiter__(self):
        for b in self.final.content:
            yield NS(type="content_block_start", content_block=b)
            if b.type == "text":
                yield NS(type="text", text=b.text)

    async def get_final_message(self):
        return self.final


class FakeClaude:
    """Replays scripted turns through the same surface the adapters use and records requests."""

    def __init__(self, turns, title="Finding meaning at work"):
        self.turns = list(turns)
        self.title = title
        self.calls = []
        self.beta = NS(messages=NS(stream=self._stream))
        self.messages = NS(create=self._create)

    def _stream(
        self, **kwargs
    ) -> Any:  # Any: test subclasses return their own stream fakes
        # Snapshot like the real client, which serializes the request at call time.
        self.calls.append(copy.deepcopy(kwargs))
        return _Stream(self.turns.pop(0))

    async def _create(self, **kwargs):
        return turn(block("text", text=self.title))


def fake_router(fake, bedrock=None):
    """A router over FakeClaude clients: deep tier = Claude API (+ Bedrock when given), light = Claude API."""
    from app.modules.models.adapters import BedrockAdapter, ClaudeAdapter, ModelAdapter
    from app.modules.models.router import ModelRouter

    deep: list[ModelAdapter] = [ClaudeAdapter("claude-opus-5-5", client=lambda: fake)]
    if bedrock is not None:
        deep.append(BedrockAdapter("anthropic.claude-opus-5-5", client=lambda: bedrock))
    return ModelRouter(
        {
            "deep": deep,
            "standard": [ClaudeAdapter("claude-sonnet-5-5", client=lambda: fake)],
            "light": [
                ClaudeAdapter(
                    "claude-haiku-5-5", client=lambda: fake, refusal_fallback=False
                )
            ],
        }
    )


def use_fake(monkeypatch, fake, bedrock=None):
    from app.modules.agent.core import runner

    r = fake_router(fake, bedrock)
    monkeypatch.setattr(runner, "models", lambda: r)
    return r


# ---------- reading an event stream ----------


def kinds(events):
    return [e["type"] for e in events]


def shown_text(events):
    """The reply as the UI renders it: messages in order, retracted ones dropped, joined by blank lines."""
    retracted = {e["value"]["messageId"] for e in events if e["type"] == "CUSTOM"}
    parts: dict[str, str] = {}
    for e in events:
        if e["type"] == "TEXT_MESSAGE_CONTENT" and e["messageId"] not in retracted:
            parts[e["messageId"]] = parts.get(e["messageId"], "") + e["delta"]
    return "\n\n".join(parts.values())


def assert_well_formed(events):
    """Contract ordering: RUN_STARTED first, one terminal event last, START/END pairs don't overlap."""
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] in ("RUN_FINISHED", "RUN_ERROR")
    assert sum(e["type"] in ("RUN_FINISHED", "RUN_ERROR") for e in events) == 1
    if events[-1]["type"] == "RUN_ERROR":
        return
    open_ = None
    for e in events[1:-1]:
        t = e["type"]
        if t.endswith("_START"):
            assert open_ is None, f"{t} while {open_} open"
            open_ = t.removesuffix("_START")
        elif t.endswith("_END"):
            assert open_ == t.removesuffix("_END")
            open_ = None
    assert open_ is None
