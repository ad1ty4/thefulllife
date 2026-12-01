# Humsafar backend

FastAPI app running on AWS Lambda behind API Gateway (with response streaming),
storing conversations in DynamoDB and talking to Claude through the Anthropic API.

```
Browser ──Bearer <Cognito access token>──► API Gateway (REST, Cognito authorizer, STREAM)
                                              │
                                              ▼
                                  Lambda: Web Adapter → uvicorn → FastAPI (app/)  
                                              │
                          ┌───────────────────┴──────────────────┐
                          ▼                                      ▼
               DynamoDB (conversations)          Anthropic API: Claude (Workload Identity Federation)
```

## API

| Method | Path | What it does |
|---|---|---|
| `POST` | `/chat` | Talk to Humsafar. Body `{ message, conversation_id?, name? }`. Streams server-sent events. |
| `GET` | `/conversations` | The caller's conversations, newest first. |
| `GET` | `/conversations/{id}` | One conversation with its messages. |
| `GET` | `/health` | Readiness check (no auth, not exposed through API Gateway). |

`/chat` events (`data: {json}` lines):

| `type` | Fields | Meaning |
|---|---|---|
| `conversation` | `id`, `new` | Which conversation this reply belongs to (sent first). |
| `status` | `text` | What Humsafar is doing, e.g. "Looking through your conversations…" |
| `ui` | `component`, `data` | Something to render, e.g. `conversation_list` with clickable items. |
| `text` | `delta` | The next piece of the reply. |
| `error` | `message` | The model call failed; show it and offer a retry. |
| `done` | `conversation_id`, `title` | Finished. `title` is set for new conversations. |

## Code layout

- `app/main.py`: routes only.
- `app/auth.py`: the caller's identity from API Gateway's verified Cognito claims.
- `app/store.py`: DynamoDB access. Every key starts with `USER#<sub>`, so queries can't cross users.
- `app/agent/humsafar.py`: the agent loop (Anthropic Messages API streaming + tools).
- `app/agent/tools.py`: `list_conversations`, `search_conversations`, `get_conversation`.
- `app/agent/prompt.py`: Humsafar's persona.
- `scripts/build.sh`: packages the Lambda zip.

Infrastructure is not part of this layer: see [INFRA.md](INFRA.md) for what it must provide.

## Develop

```bash
cd backend
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/python -m pytest -q          # unit tests (DynamoDB via moto, model faked)
```

Run the API locally against a real table and Claude (after `aws login`, with `ANTHROPIC_API_KEY` exported):

```bash
TABLE_NAME=<table from stack output> HUMSAFAR_DEV_USER_SUB=local-dev \
  .venv/bin/python -m uvicorn app.main:app --reload --port 8000     # docs at /docs
```

`HUMSAFAR_DEV_USER_SUB` makes unauthenticated local requests act as that user. It is ignored in Lambda.

## Deploy

The AWS resources (table, Lambda function, API Gateway, role permissions) are created outside this
layer, as described in [INFRA.md](INFRA.md). This layer only ships code:

```bash
cd backend && ./scripts/build.sh          # → dist/humsafar-api.zip
aws lambda update-function-code --region ap-southeast-2 \
  --function-name humsafar-api --zip-file fileb://dist/humsafar-api.zip
```

## Models

`claude-opus-5-5` for conversations (effort `medium`) and `claude-haiku-5-5` for titles, called through the
Anthropic API. In Lambda the client authenticates with Workload Identity Federation: the function's IAM role
is exchanged for short-lived Anthropic tokens, so there is no API key. Locally it uses `ANTHROPIC_API_KEY` or
an `ant auth login` profile. Override the models with the `CHAT_MODEL_ID` / `LIGHT_MODEL_ID` env vars. Requests opt into server-side refusal fallbacks (`fallbacks: "default"`), so if a
safety classifier declines, Anthropic retries on a fallback model within the same call.
