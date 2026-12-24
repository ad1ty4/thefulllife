# Source this to point the AWS CLI, SDKs and the CDK CLI at AWS Emulator instead of real AWS:
#   source infra/local/scripts/env.sh
# Open a new shell to get back to your own AWS credentials.
EMULATOR_PORT=${EMULATOR_PORT:-9297}
EMULATOR_DIR=$HOME/.aws/emulator/$EMULATOR_PORT

export AWS_ENDPOINT_URL=https://127.0.0.1:$EMULATOR_PORT
export AWS_SHARED_CREDENTIALS_FILE=$EMULATOR_DIR/emulator_credentials
export AWS_CONFIG_FILE=$EMULATOR_DIR/config
export AWS_EC2_METADATA_DISABLED=true   # never fall back to instance credentials
export AWS_REGION=ap-southeast-2        # prod's Region; the emulator serves any, from one account
export AWS_DEFAULT_REGION=$AWS_REGION

# Environment credentials win over the credentials file: real keys must not be sent here.
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE AWS_DEFAULT_PROFILE \
  AWS_WEB_IDENTITY_TOKEN_FILE AWS_ROLE_ARN AWS_ROLE_SESSION_NAME AWS_CONTAINER_CREDENTIALS_RELATIVE_URI \
  AWS_CONTAINER_CREDENTIALS_FULL_URI AWS_CONTAINER_AUTHORIZATION_TOKEN

# The emulator runs in Docker, so the ca_bundle in its config is a container path; trust this
# run's certificate by its host path instead (the CDK CLI is Node, which reads NODE_EXTRA_CA_CERTS).
export AWS_CA_BUNDLE=$EMULATOR_DIR/ca.pem
export NODE_EXTRA_CA_CERTS=$EMULATOR_DIR/ca.pem
export AWS_PAGER=""
