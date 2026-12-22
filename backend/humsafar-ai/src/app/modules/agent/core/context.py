"""What every agent receives and returns (docs/humsafar-architecture.md, Layer 1 > Interface)."""

import secrets
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from app.core.auth import User

if TYPE_CHECKING:
    from app.modules.conversations.store import Store
    from app.modules.models import ModelRouter

Outcome = Literal["success", "declined", "error", "truncated"]

MAX_DEPTH = 3  # recursion guard: base agent is depth 0


@dataclass
class RunContext:
    user: User  # the signed-in person; subagents only ever see this user's data
    thread_id: str  # conversation ID
    run_id: str
    models: "ModelRouter"  # layer 2: the only way an agent reaches a model
    store: "Store"  # conversation storage, always scoped by user.sub
    parent_run_id: str | None = None  # set for subagents
    depth: int = 0
    trace_id: str = field(default_factory=lambda: secrets.token_hex(8))
    history: list[dict] = field(
        default_factory=list
    )  # this conversation before the current turn (base agent)
    display_name: str | None = None
    # Budget (shared by the whole turn) comes with the router's budget step.

    def child(self, run_id: str) -> "RunContext":
        """Context for a subagent: same user, conversation, trace and router; no conversation history
        (a subagent works from the task its parent wrote)."""
        return replace(
            self,
            run_id=run_id,
            parent_run_id=self.run_id,
            depth=self.depth + 1,
            history=[],
        )


@dataclass
class AgentResult:
    """What an agent hands back when it is done: to its parent, or to the runner for the base agent."""

    text: str  # the reply text the person saw from this agent
    data: dict[str, Any] | None = None
    outcome: Outcome = "success"
