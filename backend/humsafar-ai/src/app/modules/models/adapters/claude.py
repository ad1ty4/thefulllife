"""Claude through the Anthropic API (api.anthropic.com)."""

import os
from functools import lru_cache

import anthropic
import boto3
from anthropic.lib.credentials import WorkloadIdentityCredentials

from app import config
from app.core.tracing import ANTHROPIC_SDK_TELEMETRY

from .anthropic_messages import AnthropicMessagesAdapter, ClientFactory

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _sts_client():
    """STS as the role Anthropic trusts: assume ANTHROPIC_ROLE_ARN, or the Lambda's role if unset."""
    sts = boto3.client("sts", region_name=config.AWS_REGION)
    if not config.ANTHROPIC_ROLE_ARN:
        return sts
    # The identity token (900s below) must expire before this session does, so the session
    # runs longer. One hour is the most AWS allows when one role assumes another.
    creds = sts.assume_role(
        RoleArn=config.ANTHROPIC_ROLE_ARN,
        RoleSessionName="humsafar-ai",
        DurationSeconds=3600,
    )["Credentials"]
    return boto3.client(
        "sts",
        region_name=config.AWS_REGION,
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )


def _aws_identity_token() -> str:
    """A short-lived JWT from AWS STS naming the Anthropic access role, addressed to Anthropic.

    Called by the SDK each time it needs a new Anthropic access token (on a worker thread, so
    these blocking boto3 calls don't stall the event loop).
    """
    return _sts_client().get_web_identity_token(
        Audience=[config.ANTHROPIC_AUDIENCE],
        SigningAlgorithm="RS256",
        DurationSeconds=900,
    )["WebIdentityToken"]


@lru_cache
def default_client() -> anthropic.AsyncAnthropic:
    """Anthropic client, shared by all requests in this process.

    - Lambda: Workload Identity Federation. The Lambda's IAM role is exchanged for
      short-lived Anthropic tokens, so there is no API key anywhere.
    - Local dev: ANTHROPIC_API_KEY, or an `ant auth login` profile, via the SDK's defaults.
    """
    kwargs = {
        "timeout": 300.0,
        "max_retries": config.MODEL_MAX_RETRIES,
        "open_telemetry": ANTHROPIC_SDK_TELEMETRY,
    }
    if config.ANTHROPIC_FEDERATION_RULE_ID and not os.environ.get("ANTHROPIC_API_KEY"):
        credentials = WorkloadIdentityCredentials(
            identity_token_provider=_aws_identity_token,
            federation_rule_id=config.ANTHROPIC_FEDERATION_RULE_ID,
            organization_id=config.ANTHROPIC_ORGANIZATION_ID,
            service_account_id=config.ANTHROPIC_SERVICE_ACCOUNT_ID or None,
            workspace_id=config.ANTHROPIC_WORKSPACE_ID or None,
        )
        return anthropic.AsyncAnthropic(credentials=credentials, **kwargs)
    return anthropic.AsyncAnthropic(**kwargs)


class ClaudeAdapter(AnthropicMessagesAdapter):
    provider = "anthropic"

    def __init__(
        self,
        model_id: str,
        client: ClientFactory = default_client,
        refusal_fallback: bool = True,
        **kwargs,
    ):
        super().__init__(model_id, client, **kwargs)
        self.refusal_fallback = (
            refusal_fallback  # off for models without server-side fallbacks (Haiku)
        )

    def _stream_options(self) -> dict:
        if not self.refusal_fallback:
            return {}
        # If a safety classifier declines, Anthropic retries on a fallback model inside the same call.
        return {"betas": [FALLBACK_BETA], "fallbacks": "default"}
