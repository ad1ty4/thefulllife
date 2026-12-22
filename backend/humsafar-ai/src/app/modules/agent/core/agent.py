"""The interface every agent implements, base or sub, so agents compose into a tree or DAG.

`Agent` is a Protocol (structural typing): anything with `name`, `description` and a matching
`run` is an agent, without inheriting from this module. That lets a LangGraph graph, a Temporal
workflow client or a third-party agent sit behind a thin wrapper class of its own. The type
checker (pyright/mypy) verifies the shape where an `Agent` is expected; nothing is checked at
runtime, so the framework never uses isinstance(x, Agent).
"""

from collections.abc import AsyncIterator
from typing import Protocol

from .context import AgentResult, RunContext


class Agent(Protocol):
    name: str  # identifier; also names its delegate_<name> / handoff_<name> tools
    description: str  # the parent's model reads this to decide whether to route to it

    def run(self, task: str, ctx: RunContext) -> AsyncIterator[dict | AgentResult]:
        """An async generator: yield stream-contract events while working; the last item is the
        AgentResult (async generators can't return a value).

        Agents don't raise for model failures: they finish with outcome="error", and their caller
        decides (the runner sends RUN_ERROR; an orchestrator carries on without that subagent).
        """
        ...
