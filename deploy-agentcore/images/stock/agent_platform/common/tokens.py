"""Who's calling the deploy server (agent.py), as a token from the app's identity provider says: the person a run is
for, never the `user_id` the caller sent. The way in checks the token first (docs/aws-strands.md: the load
balancer's JWT validation); the server checks it again, so the person's proven here, whatever reached its port.

Checked by PyJWT: signed by one of the issuer's keys, by that key's own algorithm, never the one the token names;
the issuer's (`iss`); in its time (`exp`, and `nbf` where it has one); and for one of the audience: its `aud` (a
string, or a list), or `client_id` (Cognito's access tokens, which have no `aud`). The person is its subject (`sub`),
or the claim the issuer names people by (Entra ID's `oid`: its `sub` differs by app).
The issuer's keys (its JWKS) are kept 5 minutes, so a key it drops is dropped here too, and fetched again for a key
not among them, at most every 30 seconds (PyJWT's: a forger's made-up key ids don't send it to the issuer each call).

`exchanged(...)`: a person's token exchanged for one on their behalf, at the issuer's own token endpoint (RFC 8693's
token exchange), as a confidential client: what AgentCore Identity's vault does for an agent on AWS, asked directly
where there's no vault (this machine, a provider like Keycloak). Ours, in a platform service's place: said as such.
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from typing import Any

import jwt

EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS = "urn:ietf:params:oauth:token-type:access_token"
_ENDPOINTS: dict[str, str] = {}  # each issuer's token endpoint, as its metadata says it


class Refused(Exception):
    """A call without a valid token: who's calling isn't known."""


class Tokens:
    """An issuer's tokens (`issuer`), its keys at `jwks` (their URL), for one of `audience`; the person, the claim
    `user` (`sub`, unless the issuer names people by another)."""

    def __init__(self, issuer: str, jwks: str, audience: Sequence[str], user: str = "sub") -> None:
        if not audience:
            raise ValueError("an issuer's tokens are checked for an audience too")
        self.issuer, self.audience, self.claim = issuer, set(audience), user
        self.keys = jwt.PyJWKClient(jwks, timeout=10)  # its own defaults: kept 5 minutes, fetched again after 30s

    def claims(self, authorization: str | None) -> dict[str, Any]:
        """A call's token's claims, from its `Authorization` header (`Bearer <token>`), checked; a person among them."""
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise Refused("no bearer token: who's calling isn't known")
        try:
            key = self.keys.get_signing_key_from_jwt(token.strip())
            claims = jwt.decode(token.strip(), key, algorithms=[key.algorithm_name], issuer=self.issuer,
                                options={"require": ["exp", "iss"], "verify_aud": False})
        except jwt.PyJWTError as wrong:  # its keys unreachable too: refused, not let through
            raise Refused(f"the token isn't valid: {wrong}") from wrong
        said = claims.get("aud", claims.get("client_id"))
        if not ({said} if isinstance(said, str) else set(said) if isinstance(said, list) else set()) & self.audience:
            raise Refused("the token isn't for this audience")
        if not isinstance(claims.get(self.claim), str) or not claims[self.claim]:
            raise Refused(f"the token names no one: no {self.claim}")
        return claims

    def user(self, authorization: str | None) -> str:
        """The person a call's for, from its `Authorization` header: `Bearer <token>`, checked."""
        return self.claims(authorization)[self.claim]


def on_behalf(issuer: str, client_id: str, client_secret: str, *, scopes: Sequence[str] = (),
              audience: str | None = None) -> str:
    """A token on the call's person's behalf: the call's own token (agent_platform.common.callers' `token()`)
    exchanged as `exchanged` does. PermissionError for a call that came with none."""
    from agent_platform.common.callers import token
    called = token()
    if not called:
        raise PermissionError("asked on the person's behalf, by a call that came with no token of theirs")
    return exchanged(issuer, client_id, client_secret, called, scopes=scopes, audience=audience)


def exchanged(issuer: str, client_id: str, client_secret: str, subject_token: str, *, scopes: Sequence[str] = (),
              audience: str | None = None, subject_token_type: str = ACCESS) -> str:
    """An access token on the subject's behalf, for `audience` with `scopes`: `subject_token` (a person's, whom the
    client is among the audience of) exchanged at `issuer`'s token endpoint (found in its OpenID metadata), the
    client signing in by its secret (HTTP Basic). Refused, with what the issuer said, where it gives none."""
    issuer = issuer.rstrip("/")
    if issuer not in _ENDPOINTS:
        with urllib.request.urlopen(f"{issuer}/.well-known/openid-configuration", timeout=10) as said:
            _ENDPOINTS[issuer] = json.load(said)["token_endpoint"]
    form = {"grant_type": EXCHANGE, "subject_token": subject_token, "subject_token_type": subject_token_type,
            "requested_token_type": ACCESS, **({"audience": audience} if audience else {}),
            **({"scope": " ".join(scopes)} if scopes else {})}
    basic = base64.b64encode(f"{urllib.parse.quote(client_id, safe='')}:"
                             f"{urllib.parse.quote(client_secret, safe='')}".encode()).decode()
    asked = urllib.request.Request(_ENDPOINTS[issuer], data=urllib.parse.urlencode(form).encode(),
                                   headers={"Authorization": f"Basic {basic}"})
    try:
        with urllib.request.urlopen(asked, timeout=10) as said:
            return str(json.load(said)["access_token"])
    except urllib.error.HTTPError as wrong:
        raise Refused(f"the issuer exchanged no token: {wrong.code} {wrong.read().decode(errors='replace')[:300]}") \
            from wrong
