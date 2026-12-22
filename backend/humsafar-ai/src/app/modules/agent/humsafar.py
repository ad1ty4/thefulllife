"""Humsafar: the base agent of The Full Life, built on the generic agent framework (core/).

What makes it Humsafar is only what's here: the persona and the person's session context, the
conversation history, the memory tools, and how it asks for a model (deep tier, Claude family,
sensitive data). The tool loop, model routing, subagent delegation and the turn lifecycle come
from the framework (docs/humsafar-architecture.md, Layer 1).

Subagents: pass agents as `delegates` (Humsafar asks them and writes the reply) or `handoffs`
(they reply to the person directly). None are registered yet.

Stream-contract events it produces (events.py, docs/humsafar-stream-contract.md), wrapped by the
runner in RUN_STARTED ... RUN_FINISHED / RUN_ERROR:

    REASONING_START / REASONING_END               the model is thinking ("Reflecting…")
    TEXT_MESSAGE_START / CONTENT / END            reply text; one message per model round
    TOOL_CALL_START / TOOL_CALL_END               a tool is running (the UI owns the labels)
    ACTIVITY_SNAPSHOT                             a component to render (conversation_list)
    CUSTOM humsafar.retract                       drop a message already shown (refusal, model switch)
    SUBAGENT_STARTED / FINISHED / ERROR           a subagent's progress (when subagents are registered)
"""

from collections.abc import AsyncIterator, Sequence
from typing import cast, get_args

from app import config
from app.core.auth import User
from app.modules.conversations.store import Store
from app.modules.models.types import Effort

from . import tools
from .core import Agent, ModelAgent, RunContext, Tool, run_turn, subagent_tools
from .prompt import PERSONA, session_context

DECLINED = "That’s something I can’t help with here. Is there another way I can be with you on this?"


def _to_model_messages(history: list[dict], new_message: str) -> list[dict]:
    """Stored messages -> neutral model messages: start with a user turn, alternate roles."""
    turns: list[dict] = []
    for m in history + [{"role": "user", "content": new_message}]:
        text = (m["content"] or "").strip()
        if not text or m["role"] not in ("user", "assistant"):
            continue
        if turns and turns[-1]["role"] == m["role"]:
            turns[-1]["content"] += "\n\n" + text
        else:
            turns.append({"role": m["role"], "content": text})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    return turns


class HumsafarAgent(ModelAgent):
    name = "humsafar"
    description = "Humsafar, a warm wellbeing companion for The Full Life."

    tier = "deep"
    prefer_family = "claude"  # keep the persona's voice consistent across failover
    data_class = "sensitive"
    declined_text = DECLINED

    def __init__(self, delegates: Sequence[Agent] = (), handoffs: Sequence[Agent] = ()):
        effort = config.CHAT_EFFORT
        self.effort = cast(Effort, effort) if effort in get_args(Effort) else None
        self.max_output_tokens = config.MAX_OUTPUT_TOKENS
        self.max_tool_rounds = config.MAX_TOOL_ROUNDS
        self._subagent_tools = subagent_tools(delegates, handoffs)

    def system(self, ctx: RunContext) -> list[dict]:
        # Stable persona first (cached); the per-person, per-day context after it.
        return [
            {"text": PERSONA, "cache": True},
            {"text": session_context(ctx.display_name)},
        ]

    def messages(self, task: str, ctx: RunContext) -> list[dict]:
        return _to_model_messages(ctx.history, task)

    def tools(self, ctx: RunContext) -> list[Tool]:
        return tools.TOOLS + self._subagent_tools


def run(
    user: User,
    conversation_id: str | None,
    message: str,
    name: str | None,
    store: Store | None = None,
) -> AsyncIterator[dict]:
    """One turn with Humsafar as the top-level agent."""
    return run_turn(HumsafarAgent(), user, conversation_id, message, name, store)
