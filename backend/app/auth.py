"""Who is calling.

In Lambda, API Gateway's Cognito authorizer has already verified the access token
before the request arrives. The Lambda Web Adapter passes API Gateway's request
context (including the verified claims) in the `x-amzn-request-context` header.

As a guard against a forged context header, we also require that the claims match
the bearer token itself, which is the one API Gateway verified.
"""
import base64
import json
from dataclasses import dataclass

from fastapi import HTTPException, Request

from . import config


@dataclass(frozen=True)
class User:
    sub: str


def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Not signed in")


def _jwt_payload(token: str) -> dict:
    try:
        body = token.split(".")[1]
        body += "=" * (-len(body) % 4)
        return json.loads(base64.urlsafe_b64decode(body))
    except Exception:
        raise _unauthorized()


def current_user(request: Request) -> User:
    raw_ctx = request.headers.get("x-amzn-request-context")
    if raw_ctx:
        try:
            claims = (json.loads(raw_ctx).get("authorizer") or {}).get("claims") or {}
        except ValueError:
            raise _unauthorized()

        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise _unauthorized()
        token_claims = _jwt_payload(auth.split(" ", 1)[1].strip())

        sub = claims.get("sub")
        if not sub or token_claims.get("sub") != sub:
            raise _unauthorized()
        if token_claims.get("token_use") != "access":
            raise _unauthorized()
        if config.COGNITO_CLIENT_ID and token_claims.get("client_id") != config.COGNITO_CLIENT_ID:
            raise _unauthorized()
        return User(sub=sub)

    if config.DEV_USER_SUB:
        return User(sub=config.DEV_USER_SUB)

    raise _unauthorized()
