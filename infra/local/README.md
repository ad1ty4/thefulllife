# Local copy of production (AWS Emulator + CDK)

Runs The Full Life on your machine with the AWS parts deployed by CDK into
[AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/) instead of real AWS.
Nothing here touches your AWS account: the scripts point every AWS call at the emulator and stop
if a request would reach any account other than the emulator's `000000000000`. Sign-in is
sandboxed too: a user pool in the emulator, with a local test account.

```
http://localhost:8088 → edge ─┬─ /api/* → humsafar-api container   (prod's Lambda image)
                              └─ /*     → CloudFront → S3 bucket     (emulator, OAC)
https://localhost:8443 → edge → Cognito: sign-in page, tokens, API   (emulator)
humsafar-api → DynamoDB table `conversations`                         (emulator)
humsafar-api → the user pool's signing keys                           (emulator)
humsafar-api → Jaeger: traces, UI on http://localhost:16686
```

## What matches prod, and what doesn't

| Prod | Local | Why it differs |
|---|---|---|
| S3 bucket, private, read by CloudFront through OAC | Same, deployed by CDK | — |
| DynamoDB table `conversations` (`pk`, `sk`) | Same, deployed by CDK | — |
| CloudFront `/*` → S3 | Same, deployed by CDK | Viewer protocol is HTTP locally (the emulator's TLS certificate is new every start; no browser trusts it) |
| CloudFront `/api/*` → Lambda Function URL | The edge (nginx) sends `/api/*` to the backend: nothing cached, all headers passed, 30 s read timeout, not buffered | The emulator's CloudFront only forwards to origins the emulator serves itself |
| Cognito: Google (and Facebook) through the hosted UI, code flow with PKCE | User pool and app client deployed by CDK; email and password on the pool's own sign-in page, code flow with PKCE. Same token claims and issuer format; the backend verifies them the same way | The emulator can't federate to Google or Facebook |
| Cognito domain (`*.auth.<region>.amazoncognito.com`) | `https://localhost:8443`, the edge in front of the emulator's Cognito, with a certificate from mkcert | Amplify reaches Cognito over HTTPS only, and the emulator's own certificate is new every start |
| Traces: spans to AWS X-Ray (CloudWatch Transaction Search) | The same spans, sent to Jaeger | X-Ray is an AWS service the emulator doesn't run |
| Backend: Lambda, container image with Lambda Web Adapter | The **same image** (`backend/humsafar-ai/Dockerfile`), run as a container; the Web Adapter stays idle outside Lambda and uvicorn serves directly | The emulator can't run container-image Lambdas, and its zip Lambdas can't load FastAPI's native wheels (`pydantic-core`) |

Checked against AWS Emulator v1.0.1367. If a later release runs image Lambdas and forwards
CloudFront to them, the backend can move into the stack.

## Prerequisites

- Docker
- [uv](https://docs.astral.sh/uv/): the CDK app is Python (`aws-cdk-lib`), locked in `uv.lock`
- Node.js: the CDK CLI is a Node program in every CDK language, and Python CDK runs its
  library through Node (jsii) underneath. Use an LTS release (22, 24 or 26; `engines` in
  `package.json`); jsii warns on others
- The AWS CLI v2, `jq` and `openssl`
- [mkcert](https://github.com/FiloSottile/mkcert), with its local CA trusted once:
  `brew install mkcert && mkcert -install`. That adds a CA that only this machine knows to your
  login keychain (macOS asks you first). `up.sh` stops and says so if it's missing
- `npm install` and `uv sync` in this folder, once

## Use

```bash
cd infra/local
npm install && uv sync                        # once: CDK CLI, CDK library
ant auth login                                # once: model calls use this sign-in (or set ANTHROPIC_API_KEY)
scripts/up.sh                                 # build, start, deploy, upload; prints the URL
scripts/down.sh                               # stop everything
```

`up.sh` does the following, and is safe to run again:

1. Builds the emulator image from `emulator/Dockerfile` the first time. `--rebuild` fetches the latest emulator release.
2. Starts the emulator on `127.0.0.1:9297` (loopback only).
3. Runs `cdk bootstrap` and `cdk deploy`.
4. Creates the test account if the pool has none (a fresh emulator never does).
5. Builds the frontend against the local user pool, API and redirect URL, then uploads it as the
   prod workflow does.
6. Starts Jaeger, if it isn't running, then builds and starts the backend container, pointed at
   the local pool's signing keys and sending its spans to Jaeger.
7. Starts the edge on `localhost:8088` (app) and `localhost:8443` (Cognito, HTTPS).

| Variable | Default | |
|---|---|---|
| `LOCAL_PORT` | `8088` | Port the app is served on |
| `COGNITO_PORT` | `8443` | Port Cognito is served on, over HTTPS |
| `JAEGER_PORT` | `16686` | Port of the Jaeger UI |
| `ANTHROPIC_API_KEY` | — | Model calls with this key. Without it, the backend uses your `ant auth login` profile (below) |
| `ANTHROPIC_PROFILE` | the active one | Which `ant` profile the backend uses |
| `HUMSAFAR_DEV_USER_SUB` | — | The backend treats requests without a token as this user (for curl and scripts) |
| `EMULATOR_TELEMETRY` | `off` | Emulator usage telemetry (`on` to send it) |

### Signing in

Open http://localhost:8088 and choose **Sign in with a local test account**. The email and
password are in `.build/test-user.txt`, which only you can read. A new password is made each
time the emulator starts fresh.

The local build changes these frontend settings; a prod build never sets the last two:

| Setting | Local value |
|---|---|
| `VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_CLIENT_ID` | The local pool and client (stack outputs) |
| `VITE_COGNITO_DOMAIN` | `localhost:8443` |
| `VITE_REDIRECT_URL` | `http://localhost:8088/` |
| `VITE_COGNITO_ENDPOINT` | `https://localhost:8443`: Amplify's `userPoolEndpoint`, for token refresh and sign-out |
| `VITE_LOCAL_SIGN_IN` | `true`: shows the test-account button instead of Google and Facebook |

The backend gets the local pool and client IDs, plus `COGNITO_JWKS_URL` and
`COGNITO_JWKS_CA_FILE`. The emulator's tokens carry the real issuer format
(`https://cognito-idp.ap-southeast-2.amazonaws.com/<pool>`), so these only change where the
signing keys are fetched from. Every other check is the same as in prod: signature, issuer,
expiry, `token_use`, `client_id`.

To call the API without a token, from curl or scripts, start with
`HUMSAFAR_DEV_USER_SUB=local-dev`:

```bash
curl -N -X POST http://localhost:8088/api/chat -H 'content-type: application/json' \
  -d '{"message":"hello"}'
curl http://localhost:8088/api/conversations
```

### Model calls

Prod authenticates with Workload Identity Federation, so it holds no key. Locally, the backend
uses the same zero-argument client, which finds your `ant auth login` sign-in:

- `up.sh` mounts your `ant` folder (`~/.config/anthropic`, or `ANTHROPIC_CONFIG_DIR`) into the
  container at `/anthropic`, read-write.
- When the access token expires, the SDK renews it with the stored refresh token and writes
  the new tokens back to that folder (the refresh token may change), where `ant` reads them too.
  That's why the mount is read-write. The SDK reads the file on each call, so signing in
  again on your machine takes effect without a restart.
- If calls fail with an authentication error, check `ant auth status` and run
  `ant auth login` again. Refresh tokens expire eventually.
- With `ANTHROPIC_API_KEY` set (and not empty), the key is used instead and nothing is
  mounted.

### Traces

Open http://localhost:16686, pick the service `humsafar-ai` and find the request. A chat shows
the request, the turn, each DynamoDB call, the model routing and each model call (with tokens
and time to first output), tool calls and the title call, as in X-Ray in prod. Each log line in
`docker logs humsafar-api` ends with `trace=1-…`; that ID minus `1-` and the dash is the Jaeger
trace ID.

Spans carry IDs, counts and timings, never message text. Jaeger keeps traces in memory: they
last until `scripts/down.sh`, and survive running `up.sh` again.

### Looking inside the emulator

```bash
( source scripts/env.sh && aws dynamodb scan --table-name conversations )
( source scripts/env.sh && aws s3 ls s3://$(jq -r .HumsafarLocal.BucketName .build/outputs.json) )
docker logs -f humsafar-api
```

For a browser view, run `scripts/stackport.sh`, then open http://localhost:8080. It starts
[StackPort](https://stackport.cloud) (`uv tool install stackport`) against the emulator. It's
read-only unless you pass `--writes`. Restart it after the emulator restarts, since each run of
the emulator has new credentials and a new certificate.

`scripts/env.sh` sets the endpoint, this run's credentials and its CA certificate, and removes
any real AWS credentials from the environment. Use it in a subshell, or open a new shell after
sourcing it.

## Things to know

- **State lives in memory.** Stopping the emulator drops the table, the bucket and all chat
  history. `up.sh` deploys them again, empty.
- **The backend uses the emulator for DynamoDB and the signing keys only.**
  - It gets `AWS_ENDPOINT_URL_DYNAMODB`, not the global endpoint, so model calls go to the
    real services.
  - It uses the emulator's credentials. A tier with a `bedrock:` candidate would fail locally.
- **Emulator workarounds** (AWS Emulator v1.0.1367):
  - No user pool domain in the stack. CloudFormation's `AWS::Cognito::UserPoolDomain` sends
    the pool ID as the domain name, and the emulator serves the sign-in page without a domain
    anyway.
  - The emulator's CloudFront answers `cross-site request` (403) to requests the browser marks
    as coming from another site, such as the redirect back from sign-in. Real CloudFront
    serves them. The edge drops `Sec-Fetch-Site` before passing requests to the distribution.
  - Cognito: requests the browser marks as coming from another site (`Sec-Fetch-Site: cross-site`, or
    `Origin` on API calls) are refused with `{"error":"invalid_request"}` or
    `MissingAuthenticationTokenException`. Real Cognito accepts them, and sign-in depends on
    them, because the app sends the browser there. The edge hides those markers on `GET`
    navigations (authorize, the login page, logout) and on the Cognito API (`POST /`, for which
    it adds the CORS header itself). The sign-in form's `POST` keeps them, so the emulator still
    refuses a form posted from another site.
  - The emulator answers the CORS preflight for `/oauth2/token` with 404. The browser sends
    that preflight before Amplify's token request. The edge answers preflights on `/oauth2/*`
    itself.
- **The emulator's own ports.** The emulator serves each distribution on its own port inside its
  container. The edge finds it from the stack output `DistributionDomain`.
- **Container networking.** The backend container shares the emulator's network namespace, so
  `https://127.0.0.1:9297` matches the emulator's certificate.
- **Security.**
  - Everything listens on `127.0.0.1` only.
  - The test account exists only in the emulator. Its password is random and stays in
    `.build/test-user.txt`.
  - `mkcert -install` trusts a CA whose key stays on this machine. `mkcert -uninstall` removes
    it.
  - Never commit `~/.aws/emulator/9297/*`: it holds per-run keys and a certificate that change
    on every start.
  - Don't load production data into the emulator.

## Files

| File | |
|---|---|
| `app.py`, `stacks/local_stack.py` | CDK app (Python): table, bucket, OAC, distribution, user pool, app client |
| `pyproject.toml`, `uv.lock` | Python dependencies (uv) |
| `package.json` | Pins the CDK CLI (Node) |
| `emulator/Dockerfile` | AWS Emulator image (latest release; it runs natively only on Linux) |
| `scripts/up.sh`, `scripts/down.sh` | Start/deploy (emulator, Jaeger, backend, edge) and stop |
| `scripts/env.sh` | Point the AWS CLI, SDKs and CDK at the emulator |
| `scripts/stackport.sh` | Browse the emulator's resources in StackPort (read-only by default) |
| `.build/` | Generated: stack outputs, built frontend, edge config, `tls/` certificate, `test-user.txt` (ignored by git) |
