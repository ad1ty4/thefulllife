"""current_user tests with a locally generated RSA key standing in for Cognito's JWKS."""

import time
from types import SimpleNamespace

import jwt
import pytest
from app import config
from app.core import auth
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJWKS:
    def get_signing_key_from_jwt(self, token):
        return SimpleNamespace(key=KEY.public_key())


@pytest.fixture(autouse=True)
def fake_jwks(monkeypatch):
    monkeypatch.setattr(auth, "_jwks", FakeJWKS())
    monkeypatch.setattr(config, "DEV_USER_SUB", "")


app = FastAPI()


@app.get("/me")
def me(user: auth.CurrentUser):
    return {"sub": user.sub, "username": user.username}


client = TestClient(app)


def make_token(key=KEY, **overrides):
    now = int(time.time())
    claims = {
        "sub": "user-123",
        "iss": auth.ISSUER,
        "token_use": "access",
        "client_id": config.COGNITO_CLIENT_ID,
        "username": "google_1",
        "iat": now,
        "exp": now + 3600,
        **overrides,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})


def get_me(token=None):
    headers = {auth.TOKEN_HEADER: token} if token else {}
    return client.get("/me", headers=headers)


def test_valid_token():
    r = get_me(make_token())
    assert r.status_code == 200
    assert r.json() == {"sub": "user-123", "username": "google_1"}


@pytest.mark.parametrize(
    "token",
    [
        make_token(key=OTHER_KEY),  # forged: wrong signature
        make_token(exp=int(time.time()) - 3600),  # expired
        make_token(iss="https://cognito-idp.ap-southeast-2.amazonaws.com/other-pool"),
        make_token(token_use="id"),  # ID token, not access
        make_token(client_id="some-other-client"),
        make_token(sub=None),  # required claim missing
        "not-a-jwt",
    ],
    ids=[
        "bad-signature",
        "expired",
        "wrong-issuer",
        "id-token",
        "wrong-client",
        "no-sub",
        "garbage",
    ],
)
def test_rejected_tokens(token):
    assert get_me(token).status_code == 401


def test_unsigned_token_rejected():
    token = jwt.encode(
        {"sub": "attacker", "iss": auth.ISSUER}, key=None, algorithm="none"
    )
    assert get_me(token).status_code == 401


def test_missing_token():
    assert get_me().status_code == 401


def test_dev_user_only_without_token(monkeypatch):
    monkeypatch.setattr(config, "DEV_USER_SUB", "dev-sub")
    assert get_me().json()["sub"] == "dev-sub"
    # A bad token is still rejected even when the dev fallback is on.
    assert get_me("not-a-jwt").status_code == 401


def test_jwks_unreachable(monkeypatch):
    class Down:
        def get_signing_key_from_jwt(self, token):
            raise jwt.PyJWKClientConnectionError("down")

    monkeypatch.setattr(auth, "_jwks", Down())
    assert get_me(make_token()).status_code == 503
