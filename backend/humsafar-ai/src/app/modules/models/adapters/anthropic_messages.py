"""Shared adapter for providers that speak Anthropic's Messages API: the Claude API itself and
Claude on Amazon Bedrock (the Bedrock "Mantle" endpoint). Subclasses only supply the client and
the provider-specific request options."""

import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import anthropic
import httpx2
from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind

from app.core.tracing import traced

from ..types import (
    DataClass,
    ModelDelta,
    ModelRequest,
    ModelTurn,
    Need,
    ProviderError,
    ReasoningStarted,
    Restarted,
    Stop,
    TextDelta,
    ToolCall,
)
from .base import ModelAdapter

log = logging.getLogger("humsafar.models")

FAMILY = "anthropic-messages"

# Returns the SDK client: anthropic.AsyncAnthropic or anthropic.AsyncAnthropicBedrockMantle
# (tests pass fakes with the same surface).
ClientFactory = Callable[[], Any]

_STOPS: dict[str, Stop] = {
    "end_turn": "complete",
    "stop_sequence": "complete",
    "pause_turn": "complete",
    "tool_use": "tool_use",
    "max_tokens": "truncated",
    "model_context_window_exceeded": "truncated",
    "refusal": "declined",
}


def echo_content(content: list) -> list:
    """Assistant content to send back on the next request.

    After a server-side fallback, blocks of the declined attempt that appear before the last
    `fallback` block must not be echoed, except text (the fallback block itself stays exactly
    where it was).
    """
    last = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    return [
        b for i, b in enumerate(content) if i >= last or b.type in ("text", "fallback")
    ]


def to_messages(messages: list[dict]) -> list:
    """Neutral messages -> Messages API messages. Assistant turns this family produced are echoed
    unchanged from `native` (thinking and fallback blocks included)."""
    out = []
    for m in messages:
        native = m.get("native", {}).get(FAMILY)
        if native is not None:
            out.append({"role": m["role"], "content": native})
            continue
        content = m["content"]
        if isinstance(content, list):
            content = [_block(b) for b in content]
        out.append({"role": m["role"], "content": content})
    return out


def _block(b: dict) -> dict:
    if b["type"] == "tool_call":
        return {
            "type": "tool_use",
            "id": b["id"],
            "name": b["name"],
            "input": b["input"],
        }
    if b["type"] == "tool_result":
        return {
            "type": "tool_result",
            "tool_use_id": b["tool_call_id"],
            "content": b["content"],
            "is_error": b.get("is_error", False),
        }
    return {"type": "text", "text": b["text"]}


def _record_response(span: Span, final) -> None:
    """Model, tokens and stop reason on the call's span (never the content)."""
    usage = getattr(final, "usage", None)
    span.set_attributes(
        {
            "gen_ai.response.model": getattr(final, "model", "") or "",
            "gen_ai.response.finish_reasons": [final.stop_reason or ""],
            "gen_ai.usage.input_tokens": getattr(usage, "input_tokens", 0) or 0,
            "gen_ai.usage.output_tokens": getattr(usage, "output_tokens", 0) or 0,
            "anthropic.usage.cache_read_input_tokens": getattr(
                usage, "cache_read_input_tokens", 0
            )
            or 0,
            "anthropic.usage.cache_creation_input_tokens": getattr(
                usage, "cache_creation_input_tokens", 0
            )
            or 0,
        }
    )


def _turn(final) -> ModelTurn:
    content = list(final.content)
    last_fallback = max(
        (i for i, b in enumerate(content) if b.type == "fallback"), default=-1
    )
    served = content[
        last_fallback + 1 :
    ]  # what the model that finished the turn produced
    return ModelTurn(
        text="".join(b.text for b in served if b.type == "text"),
        tool_calls=[
            ToolCall(b.id, b.name, b.input) for b in served if b.type == "tool_use"
        ],
        stop=_STOPS.get(final.stop_reason, "complete"),
        family=FAMILY,
        native=echo_content(content),
    )


def _chat_span_name(adapter: "AnthropicMessagesAdapter", request: ModelRequest) -> str:
    return f"chat {adapter.model_id}"


def _chat_span_attributes(streaming: bool):
    def attributes(adapter: "AnthropicMessagesAdapter", request: ModelRequest) -> dict:
        return {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": adapter.provider,
            "gen_ai.request.model": adapter.model_id,
            "gen_ai.request.max_tokens": request.max_tokens,
            "humsafar.effort": request.effort or "",
            "humsafar.thinking": request.thinking,
            "humsafar.tools": len(request.tools),
            "humsafar.streaming": streaming,
        }

    return attributes


class AnthropicMessagesAdapter(ModelAdapter):
    family = FAMILY

    # Every current Claude model supports these; per-model exceptions can override in config later.
    CAPABILITIES: frozenset[Need] = frozenset(
        {"tools", "thinking", "vision", "long_context"}
    )

    def __init__(
        self,
        model_id: str,
        client: ClientFactory,
        data_classes: frozenset[DataClass] = frozenset({"sensitive", "general"}),
    ):
        super().__init__(
            model_id,
            model_family="claude",
            capabilities=self.CAPABILITIES,
            data_classes=data_classes,
        )
        self._client = client

    # ---- subclass hooks ----

    def _stream_options(self) -> dict:
        """Extra kwargs for streaming chat calls (betas, server-side fallbacks, ...)."""
        return {}

    # ---- request building ----

    def _kwargs(self, request: ModelRequest) -> dict:
        system = [
            {
                "type": "text",
                "text": s["text"],
                **({"cache_control": {"type": "ephemeral"}} if s.get("cache") else {}),
            }
            for s in request.system
        ]
        kwargs: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": request.max_tokens,
            "system": system,
            "messages": to_messages(request.messages),
        }
        if request.tools:
            # eager_input_streaming: tool inputs stream as generated; tools validate every argument themselves.
            kwargs["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.input_schema,
                    "eager_input_streaming": True,
                }
                for t in request.tools
            ]
        if request.effort:
            kwargs["output_config"] = {"effort": request.effort}
        if not request.thinking:
            kwargs["thinking"] = {"type": "disabled"}
        return kwargs

    def _error(self, e: Exception) -> ProviderError:
        # A malformed request fails on every candidate; anything else (outage, rate limit,
        # this provider's auth or model access) may work elsewhere.
        bad_request = isinstance(
            e,
            (anthropic.BadRequestError, anthropic.UnprocessableEntityError, ValueError),
        )
        return ProviderError(
            self.name, retryable=not bad_request, detail=type(e).__name__
        )

    # ---- calls ----

    @traced(
        _chat_span_name, kind=SpanKind.CLIENT, attributes=_chat_span_attributes(True)
    )
    async def stream(
        self, request: ModelRequest
    ) -> AsyncIterator[ModelDelta | ModelTurn]:
        span = trace.get_current_span()
        kwargs = {
            **self._kwargs(request),
            "cache_control": {"type": "ephemeral"},
            **self._stream_options(),
        }
        started = time.monotonic()
        first = True
        try:
            async with self._client().beta.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if first and event.type in ("text", "content_block_start"):
                        first = False
                        span.set_attribute(
                            "humsafar.time_to_first_output_ms",
                            round((time.monotonic() - started) * 1000),
                        )
                    if event.type == "text":
                        yield TextDelta(event.text)
                    elif event.type == "content_block_start":
                        kind = event.content_block.type
                        if kind == "thinking":
                            yield ReasoningStarted()
                        elif kind == "fallback":
                            span.add_event("refusal_fallback")
                            yield Restarted(
                                "declined"
                            )  # a fallback model takes over from a declining one
                final = await stream.get_final_message()
        except (anthropic.APIError, httpx2.TransportError, ValueError) as e:
            # APIError: HTTP failures, connection failures before the response, and `error` events
            # in the stream. httpx2.TransportError: the connection breaking while the body streams
            # (dropped, reset, read timeout); the SDK wraps transport errors only up to the response
            # headers, so these arrive unwrapped. ValueError: tool input the SDK couldn't parse.
            raise self._error(e) from e
        _record_response(span, final)
        yield _turn(final)

    @traced(
        _chat_span_name, kind=SpanKind.CLIENT, attributes=_chat_span_attributes(False)
    )
    async def complete(self, request: ModelRequest) -> ModelTurn:
        try:
            final = await self._client().messages.create(**self._kwargs(request))
        except (anthropic.APIError, ValueError) as e:
            raise self._error(e) from e
        _record_response(trace.get_current_span(), final)
        return _turn(final)
