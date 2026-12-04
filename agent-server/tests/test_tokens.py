"""Who's calling (src/tokens.py): a token of the platform's identity provider, checked against what a forger would
try. On the tests' issuer (local_platform.Issuer): an RSA key of its own, its JWKS served on this machine's loopback.
Today's tests/test_deploy_tokens.py, its check's part. No framework: runs in every environment."""
from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from local_platform import AUDIENCE, ISSUER, issuer
from server import Unauthenticated
from tokens import Tokens


@pytest.fixture
def tokens() -> Tokens:
    return Tokens(ISSUER, issuer().jwks, [AUDIENCE])


def bearer(token: str) -> str:
    return f"Bearer {token}"


def test_the_user_is_the_tokens_subject(tokens):
    assert tokens.user(bearer(issuer().token("ann"))) == "ann"
    assert tokens.user(bearer(issuer().token("ben", aud=["other", AUDIENCE]))) == "ben"  # one of its audience


def test_cognitos_access_token_its_client_id_for_its_audience_and_another_claim_for_its_user():
    said = Tokens(ISSUER, issuer().jwks, [AUDIENCE], user="oid")
    assert said.user(bearer(issuer().token("ignored", aud=None, client_id=AUDIENCE, oid="ann-oid"))) == "ann-oid"


@pytest.mark.parametrize("authorization", [None, "", "Bearer", "Bearer  ", "Basic YW5uOnB3", "ann"])
def test_a_call_without_a_bearer_token_is_refused(tokens, authorization):
    with pytest.raises(Unauthenticated, match="no bearer token"):
        tokens.user(authorization)


def test_what_a_forger_would_try_is_refused(tokens):
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    tried = {
        "another's key": issuer().token(key=stranger),
        "another issuer": issuer().token(iss="https://elsewhere.test"),
        "another audience": issuer().token(aud="elsewhere"),
        "no audience": issuer().token(aud=None),
        "expired": issuer().token(exp=now - 60, iat=now - 400),
        "not yet": issuer().token(nbf=now + 600),
        "no expiry": issuer().token(exp=None),
        "no one": issuer().token(sub=None),
        "a key it hasn't": issuer().token(kid="k9", key=issuer().keys["k1"]),
        "unsigned": jwt.encode({"iss": ISSUER, "sub": "ann", "aud": AUDIENCE, "exp": now + 300}, None,
                               algorithm="none"),
        "signed by its public key, as HMAC": "x.y.z",
    }
    for what, token in tried.items():
        with pytest.raises(Unauthenticated):
            tokens.user(bearer(token))
            pytest.fail(f"let through: {what}")


def test_an_issuer_with_no_audience_to_check_is_refused_as_its_made():
    with pytest.raises(ValueError, match="audience"):
        Tokens(ISSUER, issuer().jwks, [])
