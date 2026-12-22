"""Subagents as tools (docs/humsafar-architecture.md, Layer 1 > Delegation patterns).

    delegate_<name>(task)  orchestrator: run the subagent, its result becomes the tool result, the
                           calling agent continues. The subagent sends no text to the UI, only
                           SUBAGENT_* progress events.
    handoff_<name>(task)   the calling agent stops; the subagent replies to the person directly,
                           its events tagged with subagentRunId.

Several delegate calls in one model turn run one after another. Running them in parallel
(asyncio.TaskGroup) needs two things first: a Store that is safe to use from concurrent tasks,
and a contract rule for interleaved TOOL_CALL_START/END pairs, which the UI doesn't accept yet.
"""

import logging
from collections.abc import AsyncIterator, Sequence

from app.modules.agent import events
from app.modules.models import ToolCall, ToolSpec

from .agent import Agent
from .context import MAX_DEPTH, AgentResult, RunContext
from .tools import Tool, ToolOutcome

log = logging.getLogger("humsafar.agent")

_TASK_SCHEMA = {
    "type": "object",
    "properties": {
        "task": {
            "type": "string",
            "description": "What the subagent should do, with all the "
            "context it needs: it does not see this conversation.",
        }
    },
    "required": ["task"],
}

# Events a subagent may send to the UI in orchestrator mode: progress of nested subagents only.
_PROGRESS = ("SUBAGENT_STARTED", "SUBAGENT_FINISHED", "SUBAGENT_ERROR")


def _task(call: ToolCall) -> str:
    args = call.input if isinstance(call.input, dict) else {}
    return str(args.get("task") or "").strip()[:4000]


def _start(agent: Agent, call: ToolCall, ctx: RunContext) -> tuple[RunContext, dict]:
    child = ctx.child(events.new_id("r"))
    parent_subagent = (
        ctx.run_id if ctx.parent_run_id else None
    )  # the caller is itself a subagent
    started = events.subagent_started(
        child.run_id,
        agent.name,
        agent.description,
        parent_tool_call_id=call.id,
        parent_subagent_run_id=parent_subagent,
    )
    return child, started


def _finish(agent: Agent, child: RunContext, result: AgentResult) -> dict:
    if result.outcome == "error":
        return events.subagent_error(
            child.run_id, f"{agent.name} could not finish", code="unavailable"
        )
    return events.subagent_finished(child.run_id)


def _too_deep(ctx: RunContext) -> ToolOutcome | None:
    if ctx.depth + 1 > MAX_DEPTH:
        return ToolOutcome(
            {"error": "Subagents can't be nested this deep. Answer yourself."}, ok=False
        )
    return None


class DelegateTool(Tool):
    def __init__(self, agent: Agent):
        self.agent = agent
        self.spec = ToolSpec(
            f"delegate_{agent.name}",
            f"Ask the {agent.name} subagent to do a task and report back to you. "
            f"{agent.description}",
            _TASK_SCHEMA,
        )

    async def run(
        self, call: ToolCall, ctx: RunContext
    ) -> AsyncIterator[dict | ToolOutcome]:
        task = _task(call)
        if not task:
            yield ToolOutcome({"error": "task is required"}, ok=False)
            return
        if (refused := _too_deep(ctx)) is not None:
            yield refused
            return
        child, started = _start(self.agent, call, ctx)
        yield started
        result = AgentResult(text="", outcome="error")
        async for item in self.agent.run(task, child):
            if isinstance(item, AgentResult):
                result = item
            elif item.get("type") in _PROGRESS:
                yield item  # nested subagents' progress; their text and tools stay hidden
        yield _finish(self.agent, child, result)
        log.info(
            "run %s: subagent %s finished (%s)",
            ctx.run_id,
            self.agent.name,
            result.outcome,
        )
        yield ToolOutcome(
            {"outcome": result.outcome, "text": result.text, "data": result.data},
            ok=result.outcome != "error",
        )


class HandoffTool(Tool):
    wraps_call = False  # closes its own tool call before the subagent's text starts

    def __init__(self, agent: Agent):
        self.agent = agent
        self.spec = ToolSpec(
            f"handoff_{agent.name}",
            f"Hand the conversation to the {agent.name} subagent, which replies to the person "
            f"directly; you stop. {agent.description}",
            _TASK_SCHEMA,
        )

    async def run(
        self, call: ToolCall, ctx: RunContext
    ) -> AsyncIterator[dict | ToolOutcome]:
        yield events.tool_call_start(call.id, call.name)
        yield events.tool_call_end(call.id)
        task = _task(call)
        if not task:
            yield ToolOutcome({"error": "task is required"}, ok=False)
            return
        if (refused := _too_deep(ctx)) is not None:
            yield refused
            return
        child, started = _start(self.agent, call, ctx)
        yield started
        result = AgentResult(text="", outcome="error")
        async for item in self.agent.run(task, child):
            if isinstance(item, AgentResult):
                result = item
            elif item.get("type") in _PROGRESS or "subagentRunId" in item:
                yield item  # nested subagents keep their own attribution
            else:
                yield {
                    **item,
                    "subagentRunId": child.run_id,
                }  # AG-UI attribution to this subagent
        yield _finish(self.agent, child, result)
        yield ToolOutcome(
            {"outcome": result.outcome}, ok=result.outcome != "error", handoff=result
        )


def subagent_tools(
    delegates: Sequence[Agent] = (), handoffs: Sequence[Agent] = ()
) -> list[Tool]:
    return [*(DelegateTool(a) for a in delegates), *(HandoffTool(a) for a in handoffs)]
