"""Runtime settings, all from environment variables (set by CDK in Lambda)."""
import os

AWS_REGION = os.environ.get("AWS_REGION", "ap-southeast-2")
IN_LAMBDA = bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))

TABLE_NAME = os.environ.get("TABLE_NAME", "humsafar-local")

# Claude via the Anthropic API.
CHAT_MODEL_ID = os.environ.get("CHAT_MODEL_ID", "claude-opus-5-5")
CHAT_EFFORT = os.environ.get("CHAT_EFFORT", "medium")          # low | medium | high | xhigh | max
LIGHT_MODEL_ID = os.environ.get("LIGHT_MODEL_ID", "claude-haiku-5-5")   # conversation titles

# Workload Identity Federation (Lambda): the Lambda's IAM role is exchanged for short-lived
# Anthropic tokens. These ids are not secrets. Locally, leave them unset and use
# ANTHROPIC_API_KEY or `ant auth login` instead.
ANTHROPIC_FEDERATION_RULE_ID = os.environ.get("ANTHROPIC_FEDERATION_RULE_ID", "")
ANTHROPIC_ORGANIZATION_ID = os.environ.get("ANTHROPIC_ORGANIZATION_ID", "")
ANTHROPIC_SERVICE_ACCOUNT_ID = os.environ.get("ANTHROPIC_SERVICE_ACCOUNT_ID", "")
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID", "")
ANTHROPIC_AUDIENCE = "https://api.anthropic.com"

# Access tokens must come from this Cognito app client.
COGNITO_CLIENT_ID = os.environ.get("COGNITO_CLIENT_ID", "")

ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "http://localhost:5173").split(",") if o.strip()
]

# Local development only: treat unauthenticated requests as this user. Ignored in Lambda.
DEV_USER_SUB = None if IN_LAMBDA else (os.environ.get("HUMSAFAR_DEV_USER_SUB") or None)

HISTORY_MESSAGES = 20      # prior messages sent to the model each turn
MAX_TOOL_ROUNDS = 4        # tool calls Humsafar may chain before it must answer
MAX_OUTPUT_TOKENS = 32000
