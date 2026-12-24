"""Who is calling: the Cognito access token in the x-humsafar-token header, verified here.

Requests arrive CloudFront -> Lambda Function URL. CloudFront's OAC uses the Authorization
header for its own SigV4 signature, so the user's token travels in x-humsafar-token instead.
Nothing upstream checks that token, so it is fully verified here: RS256 signature against
the user pool's public keys (JWKS), issuer, expiry, token_use and client_id.
"""

import logging
import ssl
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException

from .. import config

log = logging.getLogger(__name__)

TOKEN_HEADER = "x-humsafar-token"
ISSUER = f"https://cognito-idp.{config.AWS_REGION}.amazonaws.com/{config.COGNITO_USER_POOL_ID}"

# Shared by all requests: fetches the pool's public keys once and caches them,
# refetching only when a token names a key id it hasn't seen (key rotation).
_jwks = jwt.PyJWKClient(
    config.COGNITO_JWKS_URL or f"{ISSUER}/.well-known/jwks.json",
    cache_keys=True,
    lifespan=3600,
    timeout=5,
    ssl_context=(
        ssl.create_default_context(cafile=config.COGNITO_JWKS_CA_FILE)
        if config.COGNITO_JWKS_CA_FILE
        else None
    ),
)


@dataclass(frozen=True)
class User:
    sub: str
    username: str = ""


def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Not signed in")


def verify_token(token: str) -> User:
    try:
        key = _jwks.get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=ISSUER,
            leeway=30,  # small clock skew
            options={"require": ["exp", "iat", "iss", "sub", "token_use", "client_id"]},
        )
    except jwt.PyJWKClientConnectionError:
        log.exception("Could not fetch Cognito signing keys")
        raise HTTPException(
            status_code=503, detail="Sign-in check unavailable, try again"
        )
    except jwt.PyJWTError as e:
        log.info("Rejected token: %s", type(e).__name__)  # never log the token itself
        raise _unauthorized()

    # Access tokens carry client_id (no aud). ID tokens are rejected by token_use.
    if (
        claims["token_use"] != "access"
        or claims["client_id"] != config.COGNITO_CLIENT_ID
    ):
        log.info("Rejected token: wrong token_use or client_id")
        raise _unauthorized()

    return User(sub=claims["sub"], username=claims.get("username", ""))


def current_user(
    token: Annotated[str | None, Header(alias=TOKEN_HEADER)] = None,
) -> User:
    if token:
        return verify_token(token.strip())
    if config.DEV_USER_SUB:
        return User(sub=config.DEV_USER_SUB, username="dev")
    raise _unauthorized()


CurrentUser = Annotated[User, Depends(current_user)]
