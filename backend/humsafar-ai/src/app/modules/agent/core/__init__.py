"""Generic agent framework (docs/humsafar-architecture.md, Layer 1).

    Agent          interface every agent implements: run(task, ctx) yields events, then an AgentResult
    RunContext     user, conversation, run lineage, depth, router, store
    ModelAgent     a model + tools loop on the router; subclass it for a new agent
    Tool           something an agent's model can call
    DelegateTool   delegate_<name>: run a subagent, use its result, carry on (orchestrator)
    HandoffTool    handoff_<name>: let a subagent reply to the person (handoff)
    run_turn       one conversation turn with any top-level agent

Everything that streams is an async generator that yields its events and then its result as the
last item (AgentResult, ToolOutcome, CallResult): async generators can't return a value.
"""

from .agent import Agent
from .context import MAX_DEPTH, AgentResult, RunContext
from .delegation import DelegateTool, HandoffTool, subagent_tools
from .model_agent import CallResult, ModelAgent, model_call
from .runner import make_title, run_turn
from .tools import Tool, ToolOutcome

__all__ = [
    "MAX_DEPTH",
    "Agent",
    "AgentResult",
    "CallResult",
    "DelegateTool",
    "HandoffTool",
    "ModelAgent",
    "RunContext",
    "Tool",
    "ToolOutcome",
    "make_title",
    "model_call",
    "run_turn",
    "subagent_tools",
]
