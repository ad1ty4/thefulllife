"""Provider-neutral types shared by the agent (layer 1), the router (layer 2) and the adapters (layer 3).

Nothing here names a provider. Message format the agent sends:

    {"role": "user",      "content": str | [{"type": "text", "text": ...},
                                            {"type": "tool_result", "tool_call_id": ..., "content": str, "is_error": bool}]}
    {"role": "assistant", "content": str | [{"type": "text", "text": ...},
                                            {"type": "tool_call", "id": ..., "name": ..., "input": {...}}],
     "native": {<adapter family>: <provider content>}}     # optional, see ModelTurn.as_message

`native` lets an adapter echo its own content back exactly (thinking blocks, fallback blocks) when
the same family serves the next call; any other adapter uses the neutral `content`.

Streams are async generators, which can't return a value: a stream yields its events and then
its result (ModelTurn) as the last item.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

Tier = Literal["deep", "standard", "light"]
Stop = Literal["complete", "tool_use", "truncated", "declined"]
Need = Literal["tools", "thinking", "vision", "long_context"]
DataClass = Literal["sensitive", "general"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict


@dataclass
class ModelRequest:
    """What the call needs. Never a model name: the router picks the model (docs/humsafar-architecture.md,
    Layer 2). Budget fields (`allow_downgrade`, budget-derived max_tokens) come with the budget step."""

    system: list[dict]  # [{"text": ..., "cache": bool}], stable parts first
    messages: list[dict]  # neutral format, above
    tools: list[ToolSpec] = field(default_factory=list)
    # hard constraints: never broken
    tier: Tier = "standard"
    needs: set[Need] = field(default_factory=set)  # "tools" is implied by `tools`
    data_class: DataClass = "sensitive"  # which providers may see this content
    # preferences: followed when possible
    prefer_family: str | None = (
        None  # model family, e.g. "claude", to keep the persona consistent
    )
    sticky_key: str | None = (
        None  # conversation ID: stay on a fallback until its cooldown ends
    )
    # generation settings
    effort: Effort | None = None
    max_tokens: int = 32000
    thinking: bool = True  # False: ask the model not to think (cheap calls)


# ---------- streamed events: adapter -> router -> agent ----------
# Only these cross from the router to layer 1; layer 1 turns them into stream-contract (AG-UI) events.


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ReasoningStarted:
    pass


@dataclass(frozen=True)
class Restarted:
    """Output already streamed for this call is void: discard it; new text follows as a new message.
    reason "unavailable": the router switched candidate after a failure mid-stream.
    reason "declined": the provider's own refusal fallback took over from a declining model."""

    reason: Literal["unavailable", "declined"]


@dataclass(frozen=True)
class Served:
    """Which model is serving the call (router -> layer 1 only): for logs and storage, never the UI."""

    model_id: str


ModelDelta = TextDelta | ReasoningStarted | Restarted  # what an adapter yields
ModelEvent = TextDelta | ReasoningStarted | Restarted | Served  # what the router yields


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class ModelTurn:
    """The result of one model call: the last item of its stream.
    Carries what the doc lists as ToolUse, Declined and Finished: layer 1 needs them only at the end."""

    text: str  # reply text of this call (what survived any restart)
    tool_calls: list[ToolCall]
    stop: Stop
    family: str  # adapter family that produced `native`
    native: Any = field(
        default=None, repr=False
    )  # provider content to echo back on the next call
    served_by: str = ""  # set by the router, e.g. "bedrock:anthropic.claude-opus-5-5"

    def as_message(self) -> dict:
        """The assistant message to append to `ModelRequest.messages` before the tool results."""
        content: list[dict] = [{"type": "text", "text": self.text}] if self.text else []
        content += [
            {"type": "tool_call", "id": c.id, "name": c.name, "input": c.input}
            for c in self.tool_calls
        ]
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if self.native is not None:
            message["native"] = {self.family: self.native}
        return message


# ---------- errors ----------


class ModelError(Exception):
    """No model could serve the call. Layer 1 decides what the person sees."""


class ModelUnavailable(ModelError):
    """Every candidate for the tier failed with a temporary error."""


class ProviderError(Exception):
    """Raised by an adapter. `retryable`: another candidate might succeed (outage, rate limit,
    auth or model access on that provider). Not retryable: the request itself is bad, so every
    candidate would fail the same way."""

    def __init__(self, adapter: str, retryable: bool, detail: str = ""):
        super().__init__(f"{adapter}: {detail}" if detail else adapter)
        self.adapter = adapter
        self.retryable = retryable
