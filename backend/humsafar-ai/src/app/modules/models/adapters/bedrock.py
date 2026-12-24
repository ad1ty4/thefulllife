"""Claude on Amazon Bedrock, through Bedrock's Messages API endpoint ("Mantle").

Same request and response format as the Claude API, so it shares AnthropicMessagesAdapter.
Differences: AWS SigV4 auth from the default AWS credential chain (the Lambda's role), Bedrock
model IDs (`anthropic.` prefix), and no server-side `fallbacks` parameter: refusal fallbacks run
client-side through the SDK middleware instead, when BEDROCK_REFUSAL_FALLBACKS is set.
"""

from functools import lru_cache

from anthropic.lib.bedrock import AsyncAnthropicBedrockMantle
from anthropic.lib.middleware import BetaRefusalFallbackMiddleware

from app import config
from app.core.tracing import ANTHROPIC_SDK_TELEMETRY

from .anthropic_messages import AnthropicMessagesAdapter, ClientFactory


@lru_cache
def default_client() -> AsyncAnthropicBedrockMantle:
    middleware = []
    if config.BEDROCK_REFUSAL_FALLBACKS:
        middleware.append(
            BetaRefusalFallbackMiddleware(
                [{"model": m} for m in config.BEDROCK_REFUSAL_FALLBACKS]
            )
        )
    return AsyncAnthropicBedrockMantle(
        aws_region=config.BEDROCK_REGION,
        timeout=300.0,
        max_retries=config.MODEL_MAX_RETRIES,
        middleware=middleware or None,
        open_telemetry=ANTHROPIC_SDK_TELEMETRY,
    )


class BedrockAdapter(AnthropicMessagesAdapter):
    provider = "bedrock"

    def __init__(
        self,
        model_id: str,
        client: ClientFactory = default_client,
        refusal_fallback: bool = True,
        **kwargs,
    ):
        # Refusal fallbacks on Bedrock come from the client middleware (BEDROCK_REFUSAL_FALLBACKS),
        # so the flag is accepted only for a uniform constructor.
        super().__init__(model_id, client, **kwargs)
