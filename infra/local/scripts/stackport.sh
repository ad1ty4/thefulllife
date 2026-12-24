#!/usr/bin/env bash
# Opens StackPort (https://stackport.cloud), a web UI for browsing what's in AWS Emulator: the
# table and its chat history, the site bucket, the distribution, the user pool, the stacks.
#
# Usage: scripts/stackport.sh [--writes]
#   Read-only by default. --writes lets it change resources too (delete items, upload files,
#   and so on); the emulator keeps nothing across restarts anyway, but up.sh doesn't redeploy
#   what you delete while it runs.
#
# Environment:
#   STACKPORT_PORT   port the UI is served on (default 8080, on 127.0.0.1 only)
#
# Start the emulator first (scripts/up.sh). Restart this after the emulator restarts: each run
# of the emulator has new credentials and a new certificate, which StackPort reads at start.
set -euo pipefail

EMULATOR_PORT=${EMULATOR_PORT:-9297}
writes=false
[[ ${1:-} == --writes ]] && writes=true

if ! command -v stackport >/dev/null; then
  echo "StackPort is not installed: uv tool install stackport (or pip install stackport)" >&2
  exit 1
fi
if ! curl -sf --cacert "$HOME/.aws/emulator/$EMULATOR_PORT/ca.pem" \
  "https://127.0.0.1:$EMULATOR_PORT/__admin/health" >/dev/null 2>&1; then
  echo "AWS Emulator is not running on 127.0.0.1:$EMULATOR_PORT; start it with scripts/up.sh" >&2
  exit 1
fi

echo "StackPort on http://localhost:${STACKPORT_PORT:-8080} ($([[ $writes == true ]] && echo "can change resources" || echo read-only)); Ctrl+C to stop."
# StackPort finds the emulator's credentials and certificate in ~/.aws/emulator by itself.
# Real AWS credentials are removed from its environment so they can never be sent; the Region
# is the stack's (the emulator doesn't keep Regions apart, so this only keeps the views consistent).
exec env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN -u AWS_PROFILE \
  -u AWS_DEFAULT_PROFILE \
  AWS_ENDPOINT_URL="https://127.0.0.1:$EMULATOR_PORT" \
  AWS_REGION=ap-southeast-2 \
  STACKPORT_HOST=127.0.0.1 \
  STACKPORT_ALLOW_WRITES="$writes" \
  stackport serve
