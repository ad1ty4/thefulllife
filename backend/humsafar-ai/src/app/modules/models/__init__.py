"""Model layers below the agent (docs/humsafar-architecture.md):

    layer 2  router.py      candidate choice, failover, circuit breaker, stickiness
    layer 3  adapters/      ClaudeAdapter (Anthropic API), BedrockAdapter (Claude on Amazon Bedrock)

The agent talks only to the router, in the neutral types of types.py.
"""

from functools import lru_cache

from app import config

from .router import ModelRouter, build_router
from .types import (
    ModelError,
    ModelRequest,
    ModelTurn,
    ModelUnavailable,
    ReasoningStarted,
    Restarted,
    Served,
    TextDelta,
    ToolCall,
    ToolSpec,
)


@lru_cache
def default_router() -> ModelRouter:
    return build_router(config.MODEL_TIERS, config.SENSITIVE_DATA_PROVIDERS)


__all__ = [
    "ModelError",
    "ModelRequest",
    "ModelRouter",
    "ModelTurn",
    "ModelUnavailable",
    "ReasoningStarted",
    "Restarted",
    "Served",
    "TextDelta",
    "ToolCall",
    "ToolSpec",
    "build_router",
    "default_router",
]
