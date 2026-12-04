"""Who's calling: the user a token of the platform's identity provider names, never what a caller says. Today's
(agent_platform/common/tokens.py), its check ported; its exchange (a token on the user's behalf) is for later.

Checked by PyJWT: signed by one of the issuer's keys, by that key's own algorithm, never the one the token names;
the issuer's (`iss`); in its time (`exp`, and `nbf` where it has one); and for one of the audience: its `aud` (a
string, or a list), or `client_id` (Cognito's access tokens, which have no `aud`). The user is its subject (`sub`),
or the claim the issuer names people by (Entra ID's `oid`: its `sub` differs by app). The issuer's keys (its JWKS)
are kept 5 minutes, and fetched again for a key not among them, at most every 30 seconds (PyJWT's: a forger's
made-up key ids don't send it to the issuer each call).

- Tokens(issuer, jwks, audience, user="sub"): `.user(authorization)`, the user a call's `Authorization` header
  (`Bearer <token>`) names, checked; server.Unauthenticated, where it names none.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import jwt

from server import Unauthenticated


class Tokens:
    """An issuer's tokens (`issuer`), its keys at `jwks` (their URL), for one of `audience`; the user, the claim
    `user` (`sub`, unless the issuer names people by another)."""

    def __init__(self, issuer: str, jwks: str, audience: Sequence[str], user: str = "sub") -> None:
        if not audience:
            raise ValueError("an issuer's tokens are checked for an audience too")
        self.issuer, self.audience, self.claim = issuer, set(audience), user
        self.keys = jwt.PyJWKClient(jwks, timeout=10)  # its own defaults: kept 5 minutes, fetched again after 30s

    def claims(self, authorization: str | None) -> dict[str, Any]:
        """A call's token's claims, from its `Authorization` header (`Bearer <token>`), checked; a user among them."""
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise Unauthenticated("no bearer token: who's calling isn't known")
        try:
            key = self.keys.get_signing_key_from_jwt(token.strip())
            claims = jwt.decode(token.strip(), key, algorithms=[key.algorithm_name], issuer=self.issuer,
                                options={"require": ["exp", "iss"], "verify_aud": False})
        except jwt.PyJWTError as wrong:  # its keys unreachable too: refused, not let through
            raise Unauthenticated(f"the token isn't valid: {wrong}") from wrong
        said = claims.get("aud", claims.get("client_id"))
        if not ({said} if isinstance(said, str) else set(said) if isinstance(said, list) else set()) & self.audience:
            raise Unauthenticated("the token isn't for this audience")
        if not isinstance(claims.get(self.claim), str) or not claims[self.claim]:
            raise Unauthenticated(f"the token names no one: no {self.claim}")
        return claims

    def user(self, authorization: str | None) -> str:
        """The user a call's for, from its `Authorization` header: `Bearer <token>`, checked."""
        return self.claims(authorization)[self.claim]
