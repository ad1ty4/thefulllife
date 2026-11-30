# The Full Life — frontend

React (Vite) app with Google / Facebook sign-in through Amazon Cognito.

## Run locally

```bash
cd frontend
cp .env.example .env.local   # fill in your Cognito values
npm install
npm run dev                  # http://localhost:5173
```

## One-time AWS setup

### 1. Cognito (region ap-south-1)
1. **Create a user pool** (Essentials tier). Sign-in option: email.
2. **Domain:** Branding → Domain → create a Cognito domain prefix, e.g. `thefulllife`
   → `thefulllife.auth.ap-south-1.amazoncognito.com`.
3. **Google:** in Google Cloud Console → APIs & Services → Credentials → OAuth client ID (Web).
   - Authorized JavaScript origin: `https://thefulllife.auth.ap-south-1.amazoncognito.com`
   - Authorized redirect URI: `https://thefulllife.auth.ap-south-1.amazoncognito.com/oauth2/idpresponse`
   - OAuth consent screen → set publishing status to **In production**.
   - In Cognito → Social and external providers → add **Google** with that client ID/secret,
     scopes `openid email profile`, map `email`, `name`.
4. **App client:** public client (no secret).
   - Allowed callback URLs: `http://localhost:5173/`, `https://app.thefulllife.in/`
   - Allowed sign-out URLs: same two
   - Identity providers: Google (and Facebook later)
   - OAuth grant: Authorization code; scopes `openid email profile`

### 2. S3 + CloudFront
1. S3 bucket, e.g. `thefulllife-app`, **Block all public access ON**.
2. CloudFront distribution → origin = the bucket with **Origin access control (OAC)**;
   let CloudFront update the bucket policy.
   - Default root object: `index.html`
   - Custom error responses: 403 and 404 → `/index.html`, response code 200 (for client-side routes)
   - Alternate domain: `app.thefulllife.in` + ACM certificate requested in **us-east-1**.
3. In Wix DNS: CNAME `app` → `dxxxxxxxx.cloudfront.net` (plus the ACM validation CNAME).

### 3. GitHub → AWS (OIDC, no access keys)
1. IAM → Identity providers → add `token.actions.githubusercontent.com`, audience `sts.amazonaws.com`.
2. IAM role `github-deploy-frontend` trusted by that provider, restricted to
   `repo:<your-github-user>/thefulllife:ref:refs/heads/master`.
   Permissions: `s3:ListBucket` on the bucket, `s3:PutObject`/`s3:DeleteObject` on `bucket/*`,
   `cloudfront:CreateInvalidation` on the distribution.
3. GitHub repo → Settings → Secrets and variables → Actions → **Variables**:

| Variable | Example |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | `arn:aws:iam::123456789012:role/github-deploy-frontend` |
| `S3_BUCKET` | `thefulllife-app` |
| `CLOUDFRONT_DISTRIBUTION_ID` | `E1ABCDEF2GHIJK` |
| `COGNITO_USER_POOL_ID` | `ap-south-1_XXXXXXXXX` |
| `COGNITO_CLIENT_ID` | `xxxxxxxxxxxxxxxxxxxxxxxxxx` |
| `COGNITO_DOMAIN` | `thefulllife.auth.ap-south-1.amazoncognito.com` |
| `APP_URL` | `https://app.thefulllife.in/` |
| `ENABLE_FACEBOOK` | `false` |

None of these are secrets (they all end up in the browser bundle), so plain variables are fine.

Every push to `master` touching `frontend/` builds and deploys (`.github/workflows/frontend.yml`).
