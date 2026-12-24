#!/usr/bin/env bash
# Stops the local copy. The emulator keeps state in memory only, so the table, bucket and
# distribution are gone with it; scripts/up.sh deploys them again.
set -euo pipefail
docker rm -f humsafar-edge humsafar-api humsafar-jaeger >/dev/null 2>&1 || true
docker stop aws-emulator >/dev/null 2>&1 || true   # started with --rm: the container goes too
echo "Stopped."
