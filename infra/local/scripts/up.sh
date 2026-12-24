#!/usr/bin/env bash
# Starts the local copy of production on AWS Emulator, then deploys and uploads everything:
#
#   http://localhost:$LOCAL_PORT → edge ─┬─ /api/* → humsafar-api container (prod's Lambda image)
#                                         └─ /*     → CloudFront (emulator) → S3 bucket (OAC)
#   https://localhost:$COGNITO_PORT → edge → Cognito (emulator): sign-in page, tokens, API
#   humsafar-api → DynamoDB table `conversations` (emulator)
#   humsafar-api → Jaeger (traces): http://localhost:$JAEGER_PORT
#
# Usage: scripts/up.sh [--rebuild]   (--rebuild: fetch the latest emulator; its state is lost)
#
# Environment:
#   LOCAL_PORT             port the app is served on (default 8088)
#   COGNITO_PORT           port Cognito is served on, over HTTPS (default 8443)
#   JAEGER_PORT            port of the Jaeger UI, where the backend's traces show (default 16686)
#   ANTHROPIC_API_KEY      optional: model calls with this key. Without it, the backend uses your
#                          `ant auth login` profile (ANTHROPIC_CONFIG_DIR, ANTHROPIC_PROFILE)
#   ANTHROPIC_PROFILE      optional: which `ant` profile (default: the active one)
#   HUMSAFAR_DEV_USER_SUB  optional: the backend treats requests without a token as this user
#   EMULATOR_TELEMETRY     emulator usage telemetry, on|off (default off)
set -euo pipefail

HERE=$(cd "$(dirname "$0")/.." && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
BUILD=$HERE/.build
LOCAL_PORT=${LOCAL_PORT:-8088}
COGNITO_PORT=${COGNITO_PORT:-8443}
JAEGER_PORT=${JAEGER_PORT:-16686}
JAEGER_IMAGE=jaegertracing/jaeger:2.23.0
APP_URL=http://localhost:$LOCAL_PORT/
EMULATOR_PORT=${EMULATOR_PORT:-9297}
NETWORK=aws-emulator
API_PORT=8080   # uvicorn in the backend image (its Dockerfile)
TEST_USER=test@example.com
mkdir -p "$BUILD" "$HOME/.aws/emulator/$EMULATOR_PORT"

say() { printf '\n==> %s\n' "$*"; }

# ---- Certificate for https://localhost (sign-in) -------------------------------------------
# Amplify reaches Cognito over HTTPS only. The emulator's own certificate is new every start,
# so the edge serves Cognito with a stable one from mkcert's local CA, which the browser trusts
# once you have run `mkcert -install`.
if ! command -v mkcert >/dev/null || [[ ! -f "$(mkcert -CAROOT)/rootCA.pem" ]]; then
  cat >&2 <<'EOF'
Local sign-in needs a certificate your browser trusts. Once, on this machine:
  brew install mkcert
  mkcert -install        # adds a CA for this machine only to your keychain; macOS asks you
Then run scripts/up.sh again.
EOF
  exit 1
fi
if [[ ! -f "$BUILD/tls/cert.pem" ]]; then
  mkdir -p "$BUILD/tls"
  mkcert -cert-file "$BUILD/tls/cert.pem" -key-file "$BUILD/tls/key.pem" \
    localhost 127.0.0.1 ::1 2>/dev/null
fi

# ---- Emulator ------------------------------------------------------------------------------
if [[ ${1:-} == --rebuild ]] || ! docker image inspect aws-emulator >/dev/null 2>&1; then
  say "Building the AWS Emulator image (latest release)"
  docker rm -f humsafar-edge humsafar-api aws-emulator >/dev/null 2>&1 || true
  docker build --pull --no-cache -t aws-emulator "$HERE/emulator"
fi

if [[ $(docker inspect -f '{{.State.Running}}' aws-emulator 2>/dev/null) != true ]]; then
  say "Starting AWS Emulator on 127.0.0.1:$EMULATOR_PORT"
  docker network create "$NETWORK" >/dev/null 2>&1 || true
  # Port published on loopback only; minimal rights; the mount is its only writable path and
  # gives the host this run's credentials and CA certificate.
  docker run -d --rm --name aws-emulator --network "$NETWORK" \
    --cap-drop ALL --security-opt no-new-privileges --read-only \
    -e EMULATOR_TELEMETRY="${EMULATOR_TELEMETRY:-off}" \
    -p "127.0.0.1:$EMULATOR_PORT:$EMULATOR_PORT" \
    -v "$HOME/.aws/emulator/$EMULATOR_PORT:/home/emulator/.aws/emulator/$EMULATOR_PORT" \
    aws-emulator -p "$EMULATOR_PORT" >/dev/null
fi
for _ in $(seq 30); do
  curl -sf --cacert "$HOME/.aws/emulator/$EMULATOR_PORT/ca.pem" \
    "https://127.0.0.1:$EMULATOR_PORT/__admin/health" >/dev/null && break
  sleep 1
done

# Everything from here talks to the emulator only.
# shellcheck source=env.sh
source "$HERE/scripts/env.sh"
account=$(aws sts get-caller-identity --query Account --output text)
if [[ $account != 000000000000 ]]; then
  echo "Refusing to go on: requests reach account $account, not the emulator." >&2
  exit 1
fi

# ---- Infrastructure (CDK) ------------------------------------------------------------------
cd "$HERE"
say "Deploying the stack with CDK"
npx cdk bootstrap "aws://000000000000/$AWS_REGION" --quiet >/dev/null
npx cdk deploy HumsafarLocal --require-approval never --outputs-file "$BUILD/outputs.json" \
  -c appUrl="$APP_URL"
out() { jq -r ".HumsafarLocal.$1" "$BUILD/outputs.json"; }
POOL_ID=$(out UserPoolId)
CLIENT_ID=$(out UserPoolClientId)

# ---- Test account --------------------------------------------------------------------------
# A fresh emulator has no users: create one with a random password, kept in a file only you
# can read (.build/ is ignored by git).
if ! aws cognito-idp admin-get-user --user-pool-id "$POOL_ID" --username "$TEST_USER" \
  >/dev/null 2>&1; then
  say "Creating the test account"
  password="$(openssl rand -base64 18 | tr -d '/+=')Aa1!"
  aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username "$TEST_USER" \
    --user-attributes Name=email,Value="$TEST_USER" Name=email_verified,Value=true \
    Name=name,Value="Test User" --message-action SUPPRESS >/dev/null
  aws cognito-idp admin-set-user-password --user-pool-id "$POOL_ID" --username "$TEST_USER" \
    --password "$password" --permanent
  (umask 077 && printf 'email:    %s\npassword: %s\n' "$TEST_USER" "$password" \
    >"$BUILD/test-user.txt")
fi

# ---- Frontend → S3 -------------------------------------------------------------------------
say "Building the frontend and uploading it to S3"
# Every Cognito and API setting points at the local copy; nothing from frontend/.env.local
# that names prod is used (variables set here win over .env files).
(cd "$ROOT/frontend" &&
  VITE_HUMSAFAR_API_URL=/api \
  VITE_REDIRECT_URL="$APP_URL" \
  VITE_COGNITO_USER_POOL_ID="$POOL_ID" \
  VITE_COGNITO_CLIENT_ID="$CLIENT_ID" \
  VITE_COGNITO_DOMAIN="localhost:$COGNITO_PORT" \
  VITE_COGNITO_ENDPOINT="https://localhost:$COGNITO_PORT" \
  VITE_LOCAL_SIGN_IN=true \
  VITE_ENABLE_FACEBOOK=false \
    npx vite build --outDir "$BUILD/site" --emptyOutDir --logLevel warn)
# As .github/workflows/deploy_frontend.yml: hashed assets cached for good, index.html never,
# then drop CloudFront's copy of index.html so the new build shows at once.
aws s3 sync "$BUILD/site" "s3://$(out BucketName)" --delete --only-show-errors \
  --exclude index.html --cache-control "public,max-age=31536000,immutable"
aws s3 cp "$BUILD/site/index.html" "s3://$(out BucketName)/index.html" --only-show-errors \
  --cache-control "no-cache"
aws cloudfront create-invalidation --distribution-id "$(out DistributionId)" \
  --paths /index.html >/dev/null

# ---- Jaeger (traces) -----------------------------------------------------------------------
# Kept running across runs, so earlier traces stay; traces are in memory only. The UI is
# published on loopback only; the backend sends spans to it over the emulator network (OTLP).
if [[ $(docker inspect -f '{{.State.Running}}' humsafar-jaeger 2>/dev/null) != true ]]; then
  say "Starting Jaeger on http://localhost:$JAEGER_PORT"
  docker rm -f humsafar-jaeger >/dev/null 2>&1 || true
  docker run -d --rm --name humsafar-jaeger --network "$NETWORK" \
    --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp \
    -p "127.0.0.1:$JAEGER_PORT:16686" \
    "$JAEGER_IMAGE" >/dev/null
fi

# ---- Backend container ---------------------------------------------------------------------
say "Building and starting the backend (the prod Lambda image, run as a container)"
docker build -q -t humsafar-api "$ROOT/backend/humsafar-ai" >/dev/null
docker rm -f humsafar-api >/dev/null 2>&1 || true
# Model calls: ANTHROPIC_API_KEY if set; otherwise your `ant auth login` profile, as the SDK
# finds it on your machine (prod uses Workload Identity Federation instead). The folder is
# mounted read-write because the SDK renews an expired access token and writes the new tokens
# (the refresh token may change) back to credentials/<profile>.json, which `ant` then reads too.
anthropic_auth=()
ant_dir=${ANTHROPIC_CONFIG_DIR:-$HOME/.config/anthropic}
if [[ -n ${ANTHROPIC_API_KEY:-} ]]; then
  anthropic_auth=(-e ANTHROPIC_API_KEY)
else
  if [[ -d $ant_dir/credentials ]]; then
    anthropic_auth=(-v "$ant_dir:/anthropic" -e ANTHROPIC_CONFIG_DIR=/anthropic -e ANTHROPIC_PROFILE)
  else
    echo "Note: no ANTHROPIC_API_KEY and no \`ant auth login\` profile; chat replies will fail." >&2
  fi
fi
# It shares the emulator's network namespace: DynamoDB is then https://127.0.0.1:<port>, which
# the emulator's certificate covers; the edge reaches uvicorn at aws-emulator:$API_PORT.
# DynamoDB and the user pool's signing keys come from the emulator; model calls go to the real
# services. Tokens carry the real issuer format, so only where the keys are fetched changes.
docker run -d --name humsafar-api --network container:aws-emulator \
  -v "$HOME/.aws/emulator/$EMULATOR_PORT:/emulator:ro" \
  -e AWS_ENDPOINT_URL_DYNAMODB="https://127.0.0.1:$EMULATOR_PORT" \
  -e AWS_SHARED_CREDENTIALS_FILE=/emulator/emulator_credentials \
  -e AWS_CA_BUNDLE=/emulator/ca.pem \
  -e AWS_REGION="$AWS_REGION" \
  -e TABLE_NAME="$(out TableName)" \
  -e COGNITO_USER_POOL_ID="$POOL_ID" \
  -e COGNITO_CLIENT_ID="$CLIENT_ID" \
  -e COGNITO_JWKS_URL="https://127.0.0.1:$EMULATOR_PORT/$POOL_ID/.well-known/jwks.json" \
  -e COGNITO_JWKS_CA_FILE=/emulator/ca.pem \
  -e HUMSAFAR_DEV_USER_SUB \
  -e ANTHROPIC_FEDERATION_RULE_ID= \
  -e OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://humsafar-jaeger:4318/v1/traces \
  ${anthropic_auth[@]+"${anthropic_auth[@]}"} \
  humsafar-api >/dev/null

# ---- Edge: localhost → API and distribution -----------------------------------------------
# Does what prod's CloudFront behaviours do with paths: /api/* to the backend, the rest to the
# distribution (S3). The emulator's CloudFront can't forward to the container itself (it only
# forwards to origins the emulator serves), and it serves each distribution on its own port
# inside its container (DistributionDomain is 127.0.0.1:<port>).
say "Serving on http://localhost:$LOCAL_PORT"
cf_domain=$(out DistributionDomain)
cf_port=${cf_domain##*:}
cat >"$BUILD/edge.conf" <<EOF
events {}
http {
  server {
    listen $LOCAL_PORT;
    proxy_http_version 1.1;
    proxy_set_header Connection "";

    # As prod's /api/* behaviour: nothing cached, every header passed, 30 s origin read
    # timeout. Not buffered, so the SSE chat stream arrives as it is written.
    location /api/ {
      proxy_pass http://aws-emulator:$API_PORT;
      proxy_buffering off;
      proxy_read_timeout 30s;
    }
    location / {
      proxy_pass http://aws-emulator:$cf_port;
      proxy_set_header Host $cf_domain;   # the emulator picks the distribution by Host
      # AWS Emulator v1.0.1367's CloudFront refuses requests a browser marks as coming from
      # another site ("cross-site request"), such as the redirect back from sign-in. Real
      # CloudFront serves them, and these are public files, so the marker is dropped here.
      proxy_set_header Sec-Fetch-Site "";
    }
  }

  # Cognito, as the browser reaches it in prod: over HTTPS on a host of its own. The emulator
  # builds its redirects and form actions from Host, so they keep pointing here.
  # AWS Emulator v1.0.1367 refuses requests a browser marks as coming from another site, which
  # real Cognito accepts and the sign-in flow depends on: the app (http://localhost) sends the
  # browser here, so its navigations arrive as Sec-Fetch-Site: cross-site, and its API calls
  # carry Origin as well. The edge hides those markers where real Cognito allows them:
  # - GET navigations (/oauth2/authorize, /login page, /logout). The sign-in form's POST keeps
  #   them, so the emulator still refuses a form posted from another site.
  # - The Cognito API (POST /, X-Amz-Target), for token refresh and sign-out; the edge then
  #   adds the CORS header itself, except on preflights, which the emulator answers correctly.
  map \$request_method \$cognito_nav_fetch_site { GET ""; default \$http_sec_fetch_site; }
  map \$request_method \$cognito_api_origin { OPTIONS \$http_origin; default ""; }
  map \$request_method \$cognito_api_cors   { OPTIONS ""; default "http://localhost:$LOCAL_PORT"; }

  server {
    listen $COGNITO_PORT ssl;
    ssl_certificate     /tls/cert.pem;
    ssl_certificate_key /tls/key.pem;
    proxy_ssl_verify on;
    proxy_ssl_trusted_certificate /emulator/ca.pem;
    proxy_ssl_name localhost;   # a name the emulator's certificate covers
    proxy_ssl_server_name on;

    location / {
      proxy_pass https://aws-emulator:$EMULATOR_PORT;
      proxy_set_header Host \$http_host;
      proxy_set_header Sec-Fetch-Site \$cognito_nav_fetch_site;
    }
    # The token endpoint is called with fetch from the app, and Chrome sends a CORS preflight
    # first, which the emulator answers with 404 (real Cognito allows it). Answer it here; the
    # emulator's own response to the POST already carries the CORS header.
    location /oauth2/ {
      if (\$request_method = OPTIONS) {
        add_header Access-Control-Allow-Origin "http://localhost:$LOCAL_PORT";
        add_header Access-Control-Allow-Methods "POST";
        add_header Access-Control-Allow-Headers \$http_access_control_request_headers;
        add_header Access-Control-Max-Age 600;
        return 204;
      }
      proxy_pass https://aws-emulator:$EMULATOR_PORT;
      proxy_set_header Host \$http_host;
      proxy_set_header Sec-Fetch-Site \$cognito_nav_fetch_site;
    }
    location = / {
      proxy_pass https://aws-emulator:$EMULATOR_PORT;
      proxy_set_header Host \$http_host;
      proxy_set_header Origin \$cognito_api_origin;
      proxy_set_header Sec-Fetch-Site "";
      proxy_set_header Sec-Fetch-Mode "";
      proxy_set_header Sec-Fetch-Dest "";
      add_header Access-Control-Allow-Origin \$cognito_api_cors always;
      add_header Access-Control-Expose-Headers "x-amzn-RequestId,x-amzn-ErrorType,x-amzn-ErrorMessage,Date" always;
    }
  }
}
EOF
docker rm -f humsafar-edge >/dev/null 2>&1 || true
docker run -d --name humsafar-edge --network "$NETWORK" \
  -p "127.0.0.1:$LOCAL_PORT:$LOCAL_PORT" \
  -p "127.0.0.1:$COGNITO_PORT:$COGNITO_PORT" \
  -v "$BUILD/edge.conf:/etc/nginx/nginx.conf:ro" \
  -v "$BUILD/tls:/tls:ro" \
  -v "$HOME/.aws/emulator/$EMULATOR_PORT:/emulator:ro" \
  public.ecr.aws/nginx/nginx:stable-alpine >/dev/null

for _ in $(seq 30); do
  curl -sf "http://localhost:$LOCAL_PORT/api/health" >/dev/null && break
  sleep 1
done
curl -sf "http://localhost:$LOCAL_PORT/api/health" >/dev/null ||
  { echo "The API did not answer on localhost:$LOCAL_PORT; see: docker logs humsafar-api" >&2; exit 1; }

say "Ready: http://localhost:$LOCAL_PORT"
echo "Traces: http://localhost:$JAEGER_PORT (service humsafar-ai)"
echo "Sign in with the test account in $BUILD/test-user.txt"
