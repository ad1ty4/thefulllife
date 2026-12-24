"""Runs one conversation turn with any top-level agent.

Owns what is the same for every agent: the run lifecycle (RUN_STARTED, then RUN_FINISHED or
RUN_ERROR), the conversation (create, history, save the turn) and the title. The agent owns
everything in between. The API route chooses the top-level agent in one line.
"""

import logging
from collections.abc import AsyncIterator

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app import config
from app.core.auth import User
from app.core.tracing import traced, tracer
from app.modules.agent import events
from app.modules.conversations.store import DEFAULT_TITLE, Store
from app.modules.models import ModelError, ModelRequest, ModelRouter, default_router

from .agent import Agent
from .context import AgentResult, RunContext

log = logging.getLogger("humsafar.runner")

_FINISH: dict[str, events.Finish] = {
    "success": "complete",
    "declined": "declined",
    "truncated": "truncated",
}


def models() -> ModelRouter:
    return default_router()


@traced("agent.turn")
async def run_turn(
    agent: Agent,
    user: User,
    conversation_id: str | None,
    message: str,
    display_name: str | None = None,
    store: Store | None = None,
) -> AsyncIterator[dict]:
    span = trace.get_current_span()
    store = store or Store()
    history: list[dict] = []
    if conversation_id is None:
        thread_id: str = (await store.create_conversation(user.sub))["id"]
    else:
        thread_id = conversation_id
        history = await store.recent_messages(
            user.sub, thread_id, config.HISTORY_MESSAGES
        )
    # A retry after a failed turn resends the message that is still unanswered at the end of the
    # history: reuse it instead of saving it twice (and sending it to the model twice).
    retry = (
        bool(history)
        and history[-1]["role"] == "user"
        and history[-1]["content"] == message
    )
    if retry:
        history = history[:-1]
    # Title after the first successful reply (retried on later turns if that one failed).
    needs_title = not any(m["role"] == "assistant" for m in history)

    span.set_attributes(
        {
            "humsafar.agent": type(agent).__name__,
            "humsafar.conversation_id": thread_id,
            "humsafar.new_conversation": conversation_id is None,
            "humsafar.retry": retry,
            "humsafar.history_messages": len(history),
        }
    )
    ctx = RunContext(
        user=user,
        thread_id=thread_id,
        run_id=events.new_id("r"),
        models=models(),
        store=store,
        history=history,
        display_name=display_name,
    )
    span.set_attribute("humsafar.run_id", ctx.run_id)
    yield events.run_started(ctx.thread_id, ctx.run_id)
    if not retry:
        await store.add_message(user.sub, ctx.thread_id, "user", message)

    result = AgentResult(text="", outcome="error")
    async for item in agent.run(message, ctx):
        if isinstance(item, AgentResult):
            result = item
        else:
            yield item

    span.set_attribute("humsafar.outcome", result.outcome)
    if result.outcome == "error":
        span.set_status(Status(StatusCode.ERROR, "no model could serve the turn"))
        # Nothing follows RUN_ERROR, and the UI discards the partial reply, so it isn't saved either.
        yield events.run_error("unavailable")
        return

    title = None
    if result.text:
        await store.add_message(user.sub, ctx.thread_id, "assistant", result.text)
        if needs_title:
            title = await make_title(ctx, message, result.text)
            await store.set_title(user.sub, ctx.thread_id, title)

    yield events.run_finished(ctx.thread_id, ctx.run_id, _FINISH[result.outcome], title)


async def make_title(ctx: RunContext, first_message: str, reply: str) -> str:
    fallback = " ".join(first_message.split()[:6])[:60] or DEFAULT_TITLE
    request = ModelRequest(
        tier="light",
        thinking=False,
        effort="low",
        max_tokens=64,
        system=[
            {
                "text": "Write a short, warm title (2 to 6 words) for this conversation. "
                "Reply with the title only, no quotes or punctuation at the end."
            }
        ],
        messages=[
            {
                "role": "user",
                "content": f"Person: {first_message[:1000]}\n\nHumsafar: {reply[:1000]}",
            }
        ],
    )
    try:
        with tracer.start_as_current_span("agent.title"):
            turn = await ctx.models.complete(request)
    except ModelError:
        log.exception("title generation failed")
        return fallback
    if turn.stop == "declined":
        return fallback
    return turn.text.strip().strip('"“”.').strip()[:60] or fallback
