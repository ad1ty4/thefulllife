# What the Humsafar API needs from infrastructure

This app layer contains code only. It creates or changes no AWS resources, roles or policies.
The resources below are created separately (by hand for now). Region: **ap-southeast-2**.
Names in `code font` are suggestions unless marked **exact**.

## 1. DynamoDB table

| Setting | Value |
|---|---|
| Name | `humsafar-conversations` |
| Partition key | **exact** `pk` (String) |
| Sort key | **exact** `sk` (String) |
| Capacity | On-demand |
| Point-in-time recovery | On |
| Deletion protection | On |

## 2. IAM role `AnthropicAccessRole` (exists)

Already has: trust for `lambda.amazonaws.com`, `AWSLambdaBasicExecutionRole`, and
`sts:GetWebIdentityToken`. Add one inline policy for the table (these four actions are all the code uses):

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"],
    "Resource": "arn:aws:dynamodb:ap-southeast-2:964992271088:table/humsafar-conversations"
  }]
}
```

Account setting (done): IAM → Account settings → Outbound web identity federation **on**.

## 3. Anthropic Workload Identity Federation (done)

Rule `fdrl_018Vw4ZbXUfK3mg4PnDL7KzV` must have subject **exactly**
`arn:aws:iam::964992271088:role/AnthropicAccessRole` and audience `https://api.anthropic.com`.

## 4. Lambda function

| Setting | Value |
|---|---|
| Name | `humsafar-api` |
| Runtime / architecture | Python 3.13 / **x86_64** |
| Handler | **exact** `run.sh` |
| Execution role | `AnthropicAccessRole` |
| Memory / timeout | 1024 MB / 5 min |
| Layer | `arn:aws:lambda:ap-southeast-2:753240598075:layer:LambdaAdapterLayerX86:30` (AWS Lambda Web Adapter 1.1.0) |
| Code | `dist/humsafar-api.zip` from `./scripts/build.sh` |
| Function URL | None (only API Gateway calls it) |

Environment variables:

| Key | Value |
|---|---|
| `AWS_LAMBDA_EXEC_WRAPPER` | `/opt/bootstrap` |
| `AWS_LWA_INVOKE_MODE` | `response_stream` |
| `AWS_LWA_READINESS_CHECK_PATH` | `/health` |
| `PORT` | `8000` |
| `TABLE_NAME` | `humsafar-conversations` |
| `COGNITO_CLIENT_ID` | `7un5h5ti2cptl68r8u7j1dtqer` |
| `ALLOWED_ORIGINS` | `https://app.thefulllife.in,http://localhost:5173` |
| `ANTHROPIC_FEDERATION_RULE_ID` | `fdrl_018Vw4ZbXUfK3mg4PnDL7KzV` |
| `ANTHROPIC_ORGANIZATION_ID` | `f3b3fe0e-aa0f-49b0-851b-a759afa31fa2` |
| `ANTHROPIC_SERVICE_ACCOUNT_ID` | `svac_01U6xSmBDC3roTqBRHboyNWD` |
| `ANTHROPIC_WORKSPACE_ID` | `wrkspc_01MWdzHp26oXCBpaqArkXSJY` |
| `CHAT_MODEL_ID` (optional) | `claude-opus-5-5` (default) or `claude-sonnet-5-5` for lower cost |
| `CHAT_EFFORT` (optional) | `medium` (default) |
| `LIGHT_MODEL_ID` (optional) | `claude-haiku-5-5` (default) |

None of these are secrets. There is no API key: the role is exchanged for short-lived Anthropic tokens.

## 5. API Gateway (REST API)

1. **Create API** → REST API → name `humsafar`, endpoint type **Regional**.
2. **Authorizers** → Create → type **Cognito**, user pool `ap-southeast-2_BoSWGgkY1`, token source `Authorization`.
3. **Resources and methods**. Create these, each with:
   - Integration: **Lambda function** `humsafar-api`, **Lambda proxy integration on**,
     **Response transfer mode: Stream**, integration timeout 300000 ms
     (only allowed above 29 s when Stream is selected); allow API Gateway to invoke the function.
   - Method request: Authorization = the Cognito authorizer, **OAuth scopes = `openid`**
     (this makes it require the access token the frontend sends).

   | Method | Resource path |
   |---|---|
   | `POST` | `/chat` |
   | `GET` | `/conversations` |
   | `GET` | `/conversations/{conversation_id}` |

4. **CORS**: on `/chat`, `/conversations` and `/conversations/{conversation_id}`, use **Enable CORS**:
   methods `GET, POST, OPTIONS`, headers `Authorization,Content-Type`, origin `*`. This only answers the
   browser's preflight; the app returns the exact allowed origin on real responses.
5. **Gateway responses**: on **Default 4XX** and **Default 5XX** add response headers
   `Access-Control-Allow-Origin: '*'` and `Access-Control-Allow-Headers: 'Authorization,Content-Type'`,
   so the browser can read a 401 from the authorizer.
6. **Deploy API** → new stage `v1`. In stage settings, set throttling to 20 requests/second, burst 40.
7. The **Invoke URL** (`https://<id>.execute-api.ap-southeast-2.amazonaws.com/v1`) becomes
   `HUMSAFAR_API_URL` for the frontend (GitHub variable and `frontend/.env.local`).

## 6. Deploying new code (app layer)

```bash
cd backend && ./scripts/build.sh
aws lambda update-function-code --region ap-southeast-2 \
  --function-name humsafar-api --zip-file fileb://dist/humsafar-api.zip
```

For CI later, the deploy role only needs `lambda:UpdateFunctionCode` (and `lambda:GetFunction`) on
`arn:aws:lambda:ap-southeast-2:964992271088:function:humsafar-api`.
