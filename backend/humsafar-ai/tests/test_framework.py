"""Layer 1: the generic agent framework, with Humsafar as one agent among others."""

import json

import pytest
from app.core.auth import User
from app.modules.agent import events
from app.modules.agent.core import (
    MAX_DEPTH,
    AgentResult,
    ModelAgent,
    RunContext,
    ToolOutcome,
    run_turn,
)
from app.modules.agent.humsafar import HumsafarAgent
from app.modules.models import ToolCall

from tests.conftest import (
    FakeClaude,
    assert_well_formed,
    collect,
    fake_router,
    kinds,
    shown_text,
    text_turn,
    tool_turn,
    use_fake,
)

pytestmark = pytest.mark.anyio

ALICE = User("alice")


class Memory(ModelAgent):
    name = "memory"
    description = "Finds what the person said in past conversations."


class Crisis(ModelAgent):
    name = "crisis"
    description = "Gives calm, immediate support with helplines."


async def turn_with(store, monkeypatch, agent, fake, message="hi"):
    use_fake(monkeypatch, fake)
    return await collect(run_turn(agent, ALICE, None, message, "Alice", store))


async def test_delegate_runs_subagent_and_hides_its_text(store, monkeypatch):
    fake = FakeClaude(
        [
            tool_turn(
                "delegate_memory",
                {"task": "What did Alice say about her job?"},
                lead_text="Let me recall.",
            ),
            text_turn("She wants to switch teams."),  # the memory subagent's own reply
            text_turn("You mentioned wanting to switch teams."),
        ]
    )
    events_ = await turn_with(
        store, monkeypatch, HumsafarAgent(delegates=[Memory()]), fake
    )

    assert_well_formed(events_)
    started = next(e for e in events_ if e["type"] == "SUBAGENT_STARTED")
    assert started["name"] == "memory" and started["parentToolCallId"] == "t1"
    assert "parentSubagentRunId" not in started
    k = kinds(events_)
    assert (
        k.index("TOOL_CALL_START")
        < k.index("SUBAGENT_STARTED")
        < k.index("SUBAGENT_FINISHED")
        < k.index("TOOL_CALL_END")
    )
    # Orchestrator mode: only Humsafar's text reaches the person and the transcript.
    assert (
        shown_text(events_)
        == "Let me recall.\n\nYou mentioned wanting to switch teams."
    )
    assert (await store.messages("alice", events_[0]["threadId"]))[-1][
        "content"
    ] == shown_text(events_)

    sub_request, final_request = fake.calls[1], fake.calls[2]
    assert sub_request["model"] == "claude-sonnet-5-5"  # subagent's own tier
    assert sub_request["messages"] == [
        {"role": "user", "content": "What did Alice say about her job?"}
    ]
    result = final_request["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "t1" and not result["is_error"]
    assert json.loads(result["content"])["text"] == "She wants to switch teams."


async def test_failed_subagent_is_reported_and_orchestrator_carries_on(
    store, monkeypatch
):
    fake = FakeClaude(
        [
            tool_turn("delegate_memory", {"task": "look"}),
            text_turn("I couldn't check just now."),
        ]
    )
    router = use_fake(monkeypatch, fake)
    router.policy["standard"] = []  # no model for the subagent's tier
    events_ = await collect(
        run_turn(HumsafarAgent(delegates=[Memory()]), ALICE, None, "hi", None, store)
    )

    assert_well_formed(events_)
    error = next(e for e in events_ if e["type"] == "SUBAGENT_ERROR")
    assert error["code"] == "unavailable"
    assert events_[-1]["type"] == "RUN_FINISHED"
    assert fake.calls[1]["messages"][-1]["content"][0]["is_error"] is True


async def test_handoff_lets_subagent_reply_directly(store, monkeypatch):
    fake = FakeClaude(
        [
            tool_turn(
                "handoff_crisis",
                {"task": "Alice feels unsafe tonight"},
                lead_text="I'm here.",
            ),
            text_turn("You're not alone. You can call Tele MANAS on 14416."),
        ]
    )
    events_ = await turn_with(
        store, monkeypatch, HumsafarAgent(handoffs=[Crisis()]), fake
    )

    assert_well_formed(events_)
    run_id = next(
        e["subagentRunId"] for e in events_ if e["type"] == "SUBAGENT_STARTED"
    )
    sub_text = [
        e
        for e in events_
        if e.get("delta") == "You're not alone. You can call Tele MANAS on 14416."
    ]
    assert (
        sub_text and sub_text[0]["subagentRunId"] == run_id
    )  # attributed to the subagent
    assert len(fake.calls) == 2  # Humsafar did not continue
    saved = (await store.messages("alice", events_[0]["threadId"]))[-1]["content"]
    assert saved == "I'm here.\n\nYou're not alone. You can call Tele MANAS on 14416."
    assert events_[-1]["result"]["finish"] == "complete"


async def test_depth_guard_refuses_deeper_delegation(store):
    ctx = RunContext(
        user=ALICE,
        thread_id="c1",
        run_id="r1",
        models=fake_router(FakeClaude([])),
        store=store,
        depth=MAX_DEPTH,
    )
    tool = HumsafarAgent(delegates=[Memory()]).tools(ctx)[-1]
    items = await collect(
        tool.run(ToolCall("t9", "delegate_memory", {"task": "x"}), ctx)
    )
    assert len(items) == 1  # no events, just the refusal
    assert isinstance(items[0], ToolOutcome) and items[0].ok is False


async def test_unknown_tool_is_an_error_result(store, monkeypatch):
    fake = FakeClaude([tool_turn("does_not_exist", {}), text_turn("Okay.")])
    events_ = await turn_with(store, monkeypatch, HumsafarAgent(), fake)
    assert_well_formed(events_)
    assert fake.calls[1]["messages"][-1]["content"][0]["is_error"] is True
    assert "TOOL_CALL_START" not in kinds(events_)


class Scripted:
    """Any object with the Agent shape works as top-level, model-driven or not: no base class needed."""

    name = "scripted"
    description = "Replies with a fixed line."

    async def run(self, task, ctx):
        message_id = events.new_id("m")
        yield events.text_message_start(message_id)
        yield events.text_message_content(message_id, f"Echo: {task}")
        yield events.text_message_end(message_id)
        yield AgentResult(text=f"Echo: {task}")


async def test_any_agent_can_be_top_level(store, monkeypatch):
    events_ = await turn_with(
        store, monkeypatch, Scripted(), FakeClaude([], title="Echoes"), message="hello"
    )
    assert_well_formed(events_)
    assert shown_text(events_) == "Echo: hello"
    assert events_[-1]["result"] == {"finish": "complete", "title": "Echoes"}


async def test_agent_error_outcome_is_run_error(store, monkeypatch):
    class Broken:
        name, description = "broken", "Always fails."

        async def run(self, task, ctx):
            yield AgentResult(text="", outcome="error")

    events_ = await turn_with(store, monkeypatch, Broken(), FakeClaude([]))
    assert kinds(events_) == ["RUN_STARTED", "RUN_ERROR"]
