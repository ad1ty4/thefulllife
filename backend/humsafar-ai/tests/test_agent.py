"""Humsafar through the whole stack: agent -> router -> adapter (fake Anthropic client) -> store (moto)."""

import anthropic
import httpx2
import pytest
from app.core.auth import User
from app.modules.agent import humsafar, tools
from app.modules.models.adapters.claude import FALLBACK_BETA

from tests.conftest import (
    FakeClaude,
    assert_well_formed,
    block,
    collect,
    kinds,
    shown_text,
    text_turn,
    tool_turn,
    turn,
    use_fake,
)

pytestmark = pytest.mark.anyio

ALICE = User("alice")


async def run(store, fake, monkeypatch, message, conversation_id=None):
    use_fake(monkeypatch, fake)
    return await collect(humsafar.run(ALICE, conversation_id, message, "Alice", store))


async def test_plain_reply_is_streamed_saved_and_titled(store, monkeypatch):
    fake = FakeClaude([text_turn("Meaning often ", "hides in small things.")])
    events = await run(store, fake, monkeypatch, "What makes work meaningful?")

    assert_well_formed(events)
    cid = events[0]["threadId"]
    assert kinds(events) == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    assert shown_text(events) == "Meaning often hides in small things."
    assert events[-1] == {
        "type": "RUN_FINISHED",
        "threadId": cid,
        "runId": events[0]["runId"],
        "result": {"finish": "complete", "title": "Finding meaning at work"},
    }

    saved = await store.messages("alice", cid)
    assert [(m["role"], m["content"]) for m in saved] == [
        ("user", "What makes work meaningful?"),
        ("assistant", "Meaning often hides in small things."),
    ]

    req = fake.calls[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["fallbacks"] == "default" and FALLBACK_BETA in req["betas"]
    assert "temperature" not in req
    assert "Alice" in req["system"][1]["text"] and "cache_control" in req["system"][0]


async def test_tool_call_shows_list_then_answers(store, monkeypatch):
    old = await store.create_conversation("alice", title="Job switch")
    await store.add_message("alice", old["id"], "user", "Should I switch jobs?")

    fake = FakeClaude(
        [
            tool_turn("list_conversations", {"limit": 5}, lead_text="Let me look."),
            text_turn("Here are your recent chats."),
        ]
    )
    events = await run(store, fake, monkeypatch, "show my old conversations")
    assert_well_formed(events)
    k = kinds(events)

    assert k[:2] == [
        "RUN_STARTED",
        "REASONING_START",
    ]  # thinking block before the lead text
    assert (
        k.index("TOOL_CALL_START")
        < k.index("ACTIVITY_SNAPSHOT")
        < k.index("TOOL_CALL_END")
    )
    call = next(e for e in events if e["type"] == "TOOL_CALL_START")
    assert call["toolCallId"] == "t1" and call["toolCallName"] == "list_conversations"
    ui = next(e for e in events if e["type"] == "ACTIVITY_SNAPSHOT")
    assert ui["activityType"] == "conversation_list"
    assert [c["id"] for c in ui["content"]["conversations"]] == [
        old["id"]
    ]  # current chat excluded
    assert k.count("TEXT_MESSAGE_START") == 2  # one message per round

    # Second request echoes the assistant turn (thinking included) and answers the tool call
    second = fake.calls[1]["messages"]
    assert [b.type for b in second[-2]["content"]] == ["thinking", "text", "tool_use"]
    result = second[-1]["content"][0]
    assert (
        result["type"] == "tool_result"
        and result["tool_use_id"] == "t1"
        and result["is_error"] is False
    )

    assert shown_text(events) == "Let me look.\n\nHere are your recent chats."
    saved = (await store.messages("alice", events[0]["threadId"]))[-1]["content"]
    assert saved == "Let me look.\n\nHere are your recent chats."


async def test_refusal_is_answered_gently_and_tools_not_run(store, monkeypatch):
    fake = FakeClaude(
        [
            turn(
                block("tool_use", id="t1", name="list_conversations", input={}),
                stop="refusal",
            )
        ]
    )
    events = await run(store, fake, monkeypatch, "something declined")
    assert_well_formed(events)
    assert not any(
        e["type"] in ("ACTIVITY_SNAPSHOT", "TOOL_CALL_START") for e in events
    )
    assert shown_text(events) == humsafar.DECLINED
    assert events[-1]["result"]["finish"] == "declined"
    assert len(fake.calls) == 1


def test_echo_drops_declined_attempt_blocks_before_fallback():
    from app.modules.models.adapters.anthropic_messages import echo_content

    content = [
        block("thinking", thinking=""),
        block("text", text="partial"),
        block("tool_use", id="x"),
        block("fallback"),
        block("thinking", thinking=""),
        block("tool_use", id="y"),
    ]
    assert [b.type for b in echo_content(content)] == [
        "text",
        "fallback",
        "thinking",
        "tool_use",
    ]


async def test_tools_cannot_read_other_users(store):
    bobs = await store.create_conversation("bob", title="Bob private")
    result, ui, ok = await tools.execute(
        "get_conversation", {"conversation_id": bobs["id"]}, "alice", store, "cX"
    )
    assert not ok and ui is None and "error" in result


async def test_continues_existing_conversation_with_history(store, monkeypatch):
    conv = await store.create_conversation("alice")
    await store.add_message("alice", conv["id"], "user", "I feel stuck")
    await store.add_message("alice", conv["id"], "assistant", "Tell me more")

    fake = FakeClaude([text_turn("I hear you.")])
    events = await run(
        store, fake, monkeypatch, "It's my career", conversation_id=conv["id"]
    )

    sent = fake.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert events[0]["threadId"] == conv["id"] and events[-1]["result"]["title"] is None


async def test_api_error_is_reported(store, monkeypatch):
    class Broken(FakeClaude):
        def _stream(self, **kwargs):
            raise anthropic.APIConnectionError(
                request=httpx2.Request("POST", "https://api.anthropic.com")
            )

    fake = Broken([])
    fake.beta.messages.stream = fake._stream
    events = await run(store, fake, monkeypatch, "hello")
    assert kinds(events) == ["RUN_STARTED", "RUN_ERROR"]
    assert events[-1]["code"] == "unavailable"


async def test_refusal_after_tool_round_keeps_earlier_text(store, monkeypatch):
    fake = FakeClaude(
        [
            tool_turn("list_conversations", {}, lead_text="Let me look."),
            turn(block("text", text="partial answer"), stop="refusal"),
        ]
    )
    events = await run(store, fake, monkeypatch, "show my chats")
    assert_well_formed(events)
    cid = events[0]["threadId"]
    saved = (await store.messages("alice", cid))[-1]
    assert saved["role"] == "assistant"
    assert (
        saved["content"] == "Let me look.\n\n" + humsafar.DECLINED
    )  # partial of the refused round not saved

    # The refused round's partial was shown, so it is retracted; the UI ends up showing what was saved.
    partial = next(
        e["messageId"]
        for e in events
        if e["type"] == "TEXT_MESSAGE_CONTENT" and e["delta"] == "partial answer"
    )
    assert {
        "type": "CUSTOM",
        "name": "humsafar.retract",
        "value": {"messageId": partial},
    } in events
    assert shown_text(events) == saved["content"]
    assert events[-1]["result"]["finish"] == "declined"


async def test_title_retried_when_first_reply_failed(store, monkeypatch):
    conv = await store.create_conversation("alice")
    await store.add_message(
        "alice", conv["id"], "user", "first try that failed"
    )  # no assistant reply saved

    fake = FakeClaude([text_turn("Here now.")], title="A second chance")
    events = await run(
        store, fake, monkeypatch, "trying again", conversation_id=conv["id"]
    )
    assert events[-1]["result"]["title"] == "A second chance"
    assert (await store.get_conversation_meta("alice", conv["id"]))[
        "title"
    ] == "A second chance"


async def test_max_tokens_finishes_truncated(store, monkeypatch):
    fake = FakeClaude(
        [turn(block("text", text="A long answer that got cut"), stop="max_tokens")]
    )
    events = await run(store, fake, monkeypatch, "tell me everything")
    assert_well_formed(events)
    assert events[-1]["result"]["finish"] == "truncated"
    assert (await store.messages("alice", events[0]["threadId"]))[-1][
        "content"
    ] == "A long answer that got cut"


async def test_api_error_after_text_does_not_save_partial(store, monkeypatch):
    from types import SimpleNamespace as NS

    class BreaksMidStream(FakeClaude):
        def _stream(self, **kwargs):
            self.calls.append(kwargs)

            class S:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *exc):
                    return False

                async def __aiter__(self):
                    yield NS(type="text", text="Half a tho")
                    raise anthropic.APIConnectionError(
                        request=httpx2.Request("POST", "https://api.anthropic.com")
                    )

            return S()

    fake = BreaksMidStream([])
    fake.beta.messages.stream = fake._stream
    events = await run(store, fake, monkeypatch, "hello")
    assert kinds(events)[-1] == "RUN_ERROR" and events[-1]["code"] == "unavailable"
    saved = await store.messages("alice", events[0]["threadId"])
    assert [m["role"] for m in saved] == [
        "user"
    ]  # the UI discards the partial, so it isn't saved


async def test_retry_after_failed_turn_does_not_duplicate_the_message(
    store, monkeypatch
):
    conv = await store.create_conversation("alice")
    await store.add_message("alice", conv["id"], "user", "I feel stuck")
    await store.add_message("alice", conv["id"], "assistant", "Tell me more")
    await store.add_message(
        "alice", conv["id"], "user", "It's my career"
    )  # its turn failed: no reply saved

    fake = FakeClaude([text_turn("I hear you.")])
    await run(
        store, fake, monkeypatch, "It's my career", conversation_id=conv["id"]
    )  # "Try again"

    saved = [
        (m["role"], m["content"]) for m in await store.messages("alice", conv["id"])
    ]
    assert saved == [
        ("user", "I feel stuck"),
        ("assistant", "Tell me more"),
        ("user", "It's my career"),
        ("assistant", "I hear you."),
    ]
    assert fake.calls[0]["messages"][-1] == {
        "role": "user",
        "content": "It's my career",
    }  # sent once


async def test_new_message_after_failed_turn_keeps_both(store, monkeypatch):
    conv = await store.create_conversation("alice")
    await store.add_message("alice", conv["id"], "user", "first try that failed")

    await run(
        store,
        FakeClaude([text_turn("Here now.")]),
        monkeypatch,
        "something else",
        conversation_id=conv["id"],
    )
    roles = [
        (m["role"], m["content"]) for m in await store.messages("alice", conv["id"])
    ]
    assert roles[:2] == [("user", "first try that failed"), ("user", "something else")]
