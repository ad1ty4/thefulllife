"""Humsafar -> UI stream events, contract v1 (docs/humsafar-stream-contract.md).

A subset of AG-UI events (https://docs.ag-ui.com/concepts/events): AG-UI event types and
camelCase field names. Provider-neutral: the agent translates the model router's neutral
events into these. Nothing here may name a provider or its event types.
"""

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any, Literal

CONTRACT_VERSION = "1"
CONTRACT_HEADER = "X-Humsafar-Contract"
log = logging.getLogger("humsafar.events")

ErrorCode = Literal["unavailable", "invalid_input", "internal"]
Finish = Literal["complete", "declined", "truncated"]

SAFE_ERROR_MESSAGE = "Humsafar couldn’t respond just now. Please try again."
PING = ": ping\n\n"  # SSE comment: keeps the connection open, parsers drop it
# Silence after which a ping is sent. Well under CloudFront's origin response timeout (30 s by
# default), the longest it waits between packets before it cuts the response.
PING_SECONDS = 15.0


def new_id(prefix: str) -> str:
    """IDs for runs ("r"), messages ("m") and tool calls ("t")."""
    return f"{prefix}_{secrets.token_hex(6)}"


# ---------- lifecycle ----------


def run_started(thread_id: str, run_id: str) -> dict:
    return {"type": "RUN_STARTED", "threadId": thread_id, "runId": run_id}


def run_finished(
    thread_id: str, run_id: str, finish: Finish, title: str | None = None
) -> dict:
    return {
        "type": "RUN_FINISHED",
        "threadId": thread_id,
        "runId": run_id,
        "result": {"finish": finish, "title": title},
    }


def run_error(code: ErrorCode, message: str = SAFE_ERROR_MESSAGE) -> dict:
    return {"type": "RUN_ERROR", "message": message, "code": code}


# ---------- reply text ----------


def text_message_start(message_id: str) -> dict:
    return {"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"}


def text_message_content(message_id: str, delta: str) -> dict:
    return {"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": delta}


def text_message_end(message_id: str) -> dict:
    return {"type": "TEXT_MESSAGE_END", "messageId": message_id}


# ---------- activity indicators ----------


def reasoning_start(message_id: str) -> dict:
    return {"type": "REASONING_START", "messageId": message_id}


def reasoning_end(message_id: str) -> dict:
    return {"type": "REASONING_END", "messageId": message_id}


def tool_call_start(tool_call_id: str, tool_call_name: str) -> dict:
    return {
        "type": "TOOL_CALL_START",
        "toolCallId": tool_call_id,
        "toolCallName": tool_call_name,
    }


def tool_call_end(tool_call_id: str) -> dict:
    return {"type": "TOOL_CALL_END", "toolCallId": tool_call_id}


# ---------- components and corrections ----------


def activity_snapshot(
    message_id: str, activity_type: str, content: dict[str, Any]
) -> dict:
    return {
        "type": "ACTIVITY_SNAPSHOT",
        "messageId": message_id,
        "activityType": activity_type,
        "content": content,
    }


def retract(message_id: str) -> dict:
    return {
        "type": "CUSTOM",
        "name": "humsafar.retract",
        "value": {"messageId": message_id},
    }


# ---------- subagents (AG-UI subagent events) ----------
# AG-UI documents these as SubagentStarted / SubagentFinished / SubagentError; the wire names follow
# its SCREAMING_CASE convention for event types. Other events a subagent sends to the UI (handoff
# mode) carry its `subagentRunId`; an event without one belongs to the base agent.


def subagent_started(
    subagent_run_id: str,
    name: str,
    description: str | None = None,
    *,
    parent_tool_call_id: str | None = None,
    parent_subagent_run_id: str | None = None,
) -> dict:
    event = {"type": "SUBAGENT_STARTED", "subagentRunId": subagent_run_id, "name": name}
    if description:
        event["description"] = description
    if parent_tool_call_id:
        event["parentToolCallId"] = parent_tool_call_id
    if parent_subagent_run_id:
        event["parentSubagentRunId"] = parent_subagent_run_id
    return event


def subagent_finished(subagent_run_id: str) -> dict:
    # No `result`: what a subagent found goes to its parent agent, not to the UI.
    return {
        "type": "SUBAGENT_FINISHED",
        "subagentRunId": subagent_run_id,
        "outcome": {"type": "success"},
    }


def subagent_error(subagent_run_id: str, message: str, code: str | None = None) -> dict:
    event = {
        "type": "SUBAGENT_ERROR",
        "subagentRunId": subagent_run_id,
        "message": message,
    }
    if code:
        event["code"] = code
    return event


# ---------- framing ----------

TERMINAL = ("RUN_FINISHED", "RUN_ERROR")


def _frame(event: dict) -> str:
    body = {**event, "timestamp": int(time.time() * 1000)}
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"


_END = object()


async def _with_pings(
    events: AsyncIterator[dict], every: float
) -> AsyncGenerator[dict | None]:
    """The events, with None after every `every` seconds without one (while the agent waits on
    a model or a tool).

    The run is consumed by one task that feeds a queue, so a timeout only cancels the wait on
    the queue, never the run, and the run stays in a single task from start to end (context
    variables and task groups held across a yield keep working)."""
    queue: asyncio.Queue[tuple[object, BaseException | None]] = asyncio.Queue(maxsize=1)

    async def pump() -> None:
        try:
            async for event in events:
                await queue.put((event, None))
        # Not swallowed: handed to the consumer, which raises it again. Every Exception must come
        # through, or the consumer waits forever; CancelledError (client gone) must not.
        except Exception as e:  # noqa: BLE001
            await queue.put((None, e))
            return
        await queue.put((_END, None))

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                event, error = await asyncio.wait_for(queue.get(), every)
            except TimeoutError:
                yield None
                continue
            if error is not None:
                raise error
            if event is _END:
                return
            yield event  # type: ignore[misc]   # a dict: _END and errors are handled above
    finally:
        # Normally already done. If the client went away, stop the run instead of leaving it running.
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def to_sse(
    events: AsyncIterator[dict], ping_every: float = PING_SECONDS
) -> AsyncIterator[str]:
    """Frame events as SSE and keep the contract's guarantees: exactly one RUN_FINISHED or
    RUN_ERROR, and nothing after it. A failure mid-stream becomes RUN_ERROR instead of a
    cut-off stream (the 200 status can no longer change). During silences it sends `: ping`."""
    thread_id: str | None = None
    run_id: str | None = None
    try:
        # aclosing: leaving early (terminal event, client gone) stops the run's task right away.
        async with contextlib.aclosing(_with_pings(events, ping_every)) as stream:
            async for event in stream:
                if event is None:
                    yield PING
                    continue
                if event["type"] == "RUN_STARTED":
                    thread_id, run_id = event["threadId"], event["runId"]
                yield _frame(event)
                if event["type"] in TERMINAL:
                    return
    except Exception:
        log.exception("chat stream failed (thread=%s run=%s)", thread_id, run_id)
        yield _frame(run_error("internal"))
        return
    # The producer stopped without a terminal event: close the run properly anyway.
    if thread_id is None or run_id is None:
        yield _frame(run_error("internal"))
    else:
        yield _frame(run_finished(thread_id, run_id, "complete"))
