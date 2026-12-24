"""Settings read from environment variables (set on the Lambda by hand)."""

import os

# Lambda sets AWS_REGION automatically.
AWS_REGION = os.environ.get("AWS_REGION", "ap-southeast-2")

# Cognito user pool and app client whose access tokens the API accepts. Not secrets.
COGNITO_USER_POOL_ID = os.environ.get(
    "COGNITO_USER_POOL_ID", "ap-southeast-2_BoSWGgkY1"
)
COGNITO_CLIENT_ID = os.environ.get("COGNITO_CLIENT_ID", "7un5h5ti2cptl68r8u7j1dtqer")

# Local development only (infra/local): fetch the pool's signing keys from AWS Emulator, whose
# tokens carry the real issuer but whose keys aren't on cognito-idp.amazonaws.com; the CA file
# trusts its certificate for that one request. Unset in prod: keys come from the issuer.
COGNITO_JWKS_URL = os.environ.get("COGNITO_JWKS_URL", "")
COGNITO_JWKS_CA_FILE = os.environ.get("COGNITO_JWKS_CA_FILE", "")

# Local development only: requests without a token act as this user.
# Never set this on the Lambda.
DEV_USER_SUB = os.environ.get("HUMSAFAR_DEV_USER_SUB", "")

# DynamoDB table: partition key `pk`, sort key `sk` (both String).
TABLE_NAME = os.environ.get("TABLE_NAME", "conversations")

# ---- Models (router policy) ----
# Each tier lists "provider:model_id" candidates in preference order; the router fails over down
# the list. Providers: "anthropic" (Claude API) and "bedrock" (Claude on Amazon Bedrock, model IDs
# with the "anthropic." prefix). Example with Bedrock as the fallback for chat:
#   MODELS_DEEP="anthropic:claude-opus-5-5,bedrock:anthropic.claude-opus-5-5"
CHAT_MODEL_ID = os.environ.get("CHAT_MODEL_ID", "claude-opus-5-5")
LIGHT_MODEL_ID = os.environ.get(
    "LIGHT_MODEL_ID", "claude-haiku-5-5"
)  # conversation titles
MODEL_TIERS = {
    "deep": os.environ.get("MODELS_DEEP", f"anthropic:{CHAT_MODEL_ID}"),
    "standard": os.environ.get("MODELS_STANDARD", "anthropic:claude-sonnet-5-5"),
    "light": os.environ.get("MODELS_LIGHT", f"anthropic:{LIGHT_MODEL_ID}"),
}
CHAT_EFFORT = os.environ.get(
    "CHAT_EFFORT", "medium"
)  # low | medium | high | xhigh | max
# Providers approved for sensitive (wellbeing) conversations: same data-processing terms,
# retention and region requirements. Others only ever receive data_class="general" calls.
SENSITIVE_DATA_PROVIDERS = [
    p.strip()
    for p in os.environ.get("SENSITIVE_DATA_PROVIDERS", "anthropic,bedrock").split(",")
    if p.strip()
]
MODEL_MAX_RETRIES = int(
    os.environ.get("MODEL_MAX_RETRIES", "2")
)  # SDK retries before the router fails over

# Claude on Amazon Bedrock (only used when a tier lists a "bedrock:" candidate). Auth is the
# default AWS credential chain (the Lambda's role); it needs Bedrock invoke access for the models.
BEDROCK_REGION = os.environ.get("BEDROCK_REGION", AWS_REGION)
# Bedrock has no server-side refusal fallback: optional client-side chain of Bedrock model IDs.
BEDROCK_REFUSAL_FALLBACKS = [
    m.strip()
    for m in os.environ.get("BEDROCK_REFUSAL_FALLBACKS", "").split(",")
    if m.strip()
]

# Claude via the Anthropic API: Workload Identity Federation on the Lambda (its IAM role is
# exchanged for short-lived Anthropic tokens; these ids are not secrets). Locally, leave them
# unset and use ANTHROPIC_API_KEY or `ant auth login` instead.
ANTHROPIC_FEDERATION_RULE_ID = os.environ.get("ANTHROPIC_FEDERATION_RULE_ID", "")
ANTHROPIC_ORGANIZATION_ID = os.environ.get("ANTHROPIC_ORGANIZATION_ID", "")
ANTHROPIC_SERVICE_ACCOUNT_ID = os.environ.get("ANTHROPIC_SERVICE_ACCOUNT_ID", "")
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID", "")
ANTHROPIC_AUDIENCE = "https://api.anthropic.com"
# Role whose identity Anthropic's federation rule trusts. The Lambda's own role assumes it, then
# asks STS for the identity token as that role. Empty: use the Lambda's role directly.
ANTHROPIC_ROLE_ARN = os.environ.get(
    "ANTHROPIC_ROLE_ARN", "arn:aws:iam::964992271088:role/AnthropicAccessRole"
)

# ---- Agent ----
HISTORY_MESSAGES = 20  # prior messages sent to the model each turn
MAX_TOOL_ROUNDS = 4  # tool calls Humsafar may chain before it must answer
MAX_OUTPUT_TOKENS = 32000
