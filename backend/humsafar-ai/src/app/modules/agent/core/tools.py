"""Tools an agent's model can call. Plain tools and subagents (delegation.py) share this interface."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from app.modules.models import ToolCall, ToolSpec

from .context import AgentResult, RunContext


@dataclass
class ToolOutcome:
    result: Any  # JSON-able value sent back to the model
    ok: bool = True  # False marks the tool result as an error for the model
    handoff: AgentResult | None = (
        None  # set by a handoff: the calling agent stops and this is its result
    )


class Tool(ABC):
    spec: ToolSpec
    # True: the agent wraps the call in TOOL_CALL_START/END (UI shows "Working on it…"-style status).
    # A handoff sets False: it closes its own tool call before the subagent starts streaming text.
    wraps_call: bool = True

    @property
    def name(self) -> str:
        return self.spec.name

    @abstractmethod
    def run(self, call: ToolCall, ctx: RunContext) -> AsyncIterator[dict | ToolOutcome]:
        """An async generator: yield stream-contract events (e.g. ACTIVITY_SNAPSHOT), then the
        ToolOutcome as the last item. Validate every argument: the model chooses them."""
