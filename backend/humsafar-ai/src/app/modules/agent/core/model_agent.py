"""ModelAgent: a generic agent driven by a model and a set of tools (the tool loop).

Subclasses supply the persona (`system`), the conversation (`messages`) and the tools; the loop,
the router calls and the translation of router events into stream-contract events live here.
Subagents are tools too (delegation.py), so a ModelAgent can delegate or hand off.
"""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.core.tracing import tracer
from app.modules.agent import events
from app.modules.models import (
    ModelError,
    ModelRequest,
    ModelTurn,
    ReasoningStarted,
    Restarted,
    Served,
    TextDelta,
)
from app.modules.models.types import DataClass, Effort, Tier

from .context import AgentResult, Outcome, RunContext
from .tools import Tool, ToolOutcome

log = logging.getLogger("humsafar.agent")


@dataclass
class CallResult:
    """Last item of model_call: the model's turn, and the IDs of the text messages still on screen
    for it (a Restarted retracts what came before)."""

    turn: ModelTurn
    shown: list[str]


async def model_call(
    request: ModelRequest, ctx: RunContext
) -> AsyncIterator[dict | CallResult]:
    """One routed model call, as stream-contract events, then a CallResult."""
    text_id = reasoning_id = None
    shown: list[str] = []
    turn: ModelTurn | None = None
    async for event in ctx.models.stream(request):
        if isinstance(event, ModelTurn):
            turn = event
        elif isinstance(event, Served):
            log.info("run %s served by %s", ctx.run_id, event.model_id)
        elif isinstance(event, ReasoningStarted):
            if text_id is None and reasoning_id is None:
                reasoning_id = events.new_id("m")
                yield events.reasoning_start(reasoning_id)
        elif isinstance(event, TextDelta):
            if reasoning_id:
                yield events.reasoning_end(reasoning_id)
                reasoning_id = None
            if text_id is None:
                text_id = events.new_id("m")
                shown.append(text_id)
                yield events.text_message_start(text_id)
            yield events.text_message_content(text_id, event.text)
        elif isinstance(event, Restarted):
            # Output already shown for this call is void: close and retract it; new text starts a new message.
            log.info("run %s: model output restarted (%s)", ctx.run_id, event.reason)
            if reasoning_id:
                yield events.reasoning_end(reasoning_id)
                reasoning_id = None
            if text_id:
                yield events.text_message_end(text_id)
                text_id = None
            for message_id in shown:
                yield events.retract(message_id)
            shown = []
    if reasoning_id:
        yield events.reasoning_end(reasoning_id)
    if text_id:
        yield events.text_message_end(text_id)
    if turn is None:
        raise ModelError("model stream ended without a result")
    yield CallResult(turn, shown)


class ModelAgent:
    """Satisfies the Agent protocol; subclasses set `name` and `description`."""

    name: str
    description: str

    # ---- routing: describe the calls, never name a model ----
    tier: Tier = "standard"
    prefer_family: str | None = None
    data_class: DataClass = "sensitive"
    effort: Effort | None = None
    max_output_tokens = 32000
    # ---- loop limits and wording ----
    max_tool_rounds = 4  # tool rounds before the agent must answer
    declined_text = "I can’t help with that one."

    # ---- what subclasses provide ----

    def system(self, ctx: RunContext) -> list[dict]:
        """System prompt blocks: [{"text": ..., "cache": bool}], stable parts first."""
        return [{"text": self.description}]

    def messages(self, task: str, ctx: RunContext) -> list[dict]:
        """Neutral model messages for this run. Default: just the task."""
        return [{"role": "user", "content": task}]

    def tools(self, ctx: RunContext) -> list[Tool]:
        return []

    # ---- the loop ----

    async def run(
        self, task: str, ctx: RunContext
    ) -> AsyncIterator[dict | AgentResult]:
        tools = {t.name: t for t in self.tools(ctx)}
        messages = self.messages(task, ctx)
        parts: list[str] = []
        outcome: Outcome = "success"

        def text() -> str:
            return "\n\n".join(parts).strip()

        try:
            for round_no in range(self.max_tool_rounds + 1):
                request = ModelRequest(
                    system=self.system(ctx),
                    messages=messages,
                    tools=[t.spec for t in tools.values()],
                    tier=self.tier,
                    prefer_family=self.prefer_family,
                    data_class=self.data_class,
                    sticky_key=ctx.thread_id,
                    effort=self.effort,
                    max_tokens=self.max_output_tokens,
                )
                call_result: CallResult | None = None
                async for item in model_call(request, ctx):
                    if isinstance(item, CallResult):
                        call_result = item
                    else:
                        yield item
                assert (
                    call_result is not None
                )  # model_call raises instead of ending without one
                turn, shown = call_result.turn, call_result.shown

                if turn.stop == "declined":
                    # The whole fallback chain declined. Keep earlier rounds' text; retract this
                    # call's partial (shown, but not this agent's words) and say so gently.
                    log.info(
                        "run %s declined (served by %s)", ctx.run_id, turn.served_by
                    )
                    for message_id in shown:
                        yield events.retract(message_id)
                    for event in self._say(self.declined_text):
                        yield event
                    parts.append(self.declined_text)
                    outcome = "declined"
                    break

                if turn.text:
                    parts.append(turn.text)
                if turn.stop == "truncated" or (
                    turn.tool_calls and round_no == self.max_tool_rounds
                ):
                    log.warning(
                        "run %s stopped (stop=%s, round=%s)",
                        ctx.run_id,
                        turn.stop,
                        round_no,
                    )
                    outcome = "truncated"
                    break
                if not turn.tool_calls:
                    break

                messages.append(turn.as_message())
                results = []
                for call in turn.tool_calls:
                    tool = tools.get(call.name)
                    result: ToolOutcome | None = None
                    if tool is None:
                        result = ToolOutcome(
                            {"error": f"Unknown tool {call.name}"}, ok=False
                        )
                    else:
                        if tool.wraps_call:
                            yield events.tool_call_start(call.id, call.name)
                        with tracer.start_as_current_span(
                            f"tool {call.name}",
                            attributes={"gen_ai.tool.name": call.name},
                        ) as span:
                            async for item in tool.run(call, ctx):
                                if isinstance(item, ToolOutcome):
                                    result = item
                                else:
                                    yield item
                            if result is None:
                                result = ToolOutcome(
                                    {"error": f"{call.name} returned no result"},
                                    ok=False,
                                )
                            span.set_attributes(
                                {
                                    "humsafar.tool_ok": result.ok,
                                    "humsafar.handoff": result.handoff is not None,
                                }
                            )
                        if tool.wraps_call:
                            yield events.tool_call_end(call.id)
                    if result.handoff is not None:
                        # Control passed to a subagent, which has already replied to the person.
                        handed = result.handoff
                        parts.append(handed.text)
                        yield AgentResult(
                            text=text(), data=handed.data, outcome=handed.outcome
                        )
                        return
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_call_id": call.id,
                            "content": json.dumps(result.result, ensure_ascii=False),
                            "is_error": not result.ok,
                        }
                    )
                messages.append({"role": "user", "content": results})
        except ModelError:
            # No model could serve a call. The caller decides what the person sees.
            log.exception("run %s: model call failed", ctx.run_id)
            yield AgentResult(text=text(), outcome="error")
            return

        yield AgentResult(text=text(), outcome=outcome)

    @staticmethod
    def _say(text: str) -> list[dict]:
        message_id = events.new_id("m")
        return [
            events.text_message_start(message_id),
            events.text_message_content(message_id, text),
            events.text_message_end(message_id),
        ]
