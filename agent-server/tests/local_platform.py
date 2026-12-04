"""The tests' own platform: an identity provider of their own (`Issuer`: an RSA key, its keys served as a JWKS on this
machine's loopback, tokens signed by it); the platform's settings (`settings`): its sessions store a folder of the
test's, its default model Anthropic's (AGENT_MODEL's, else Haiku: read only by an agent that's live); and an agent's
folder written for one agent (`placed`). Today's tests/test_deploy_tokens.py's issuer, ported."""
from __future__ import annotations

import functools
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jwt
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa

import platforms

ISSUER = "https://identity.shop.test/realm"
AUDIENCE = "shop-agents"


class Issuer:
    """An identity provider of the tests': its keys, by their ids, served as a JWKS (`jwks`, the URL); and tokens
    signed by one of them."""

    def __init__(self) -> None:
        self.keys = {"k1": rsa.generate_private_key(public_exponent=65537, key_size=2048)}
        issuer = self

        class Keys(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                said = json.dumps({"keys": [
                    {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "use": "sig",
                     "alg": "RS256"} for kid, key in issuer.keys.items()]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Keys)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.jwks = f"http://127.0.0.1:{self.server.server_port}/.well-known/jwks.json"

    def token(self, sub: str | None = "ann", kid: str = "k1", key: rsa.RSAPrivateKey | None = None,
              **claims: Any) -> str:
        """A token signed by the key `kid` names (or `key`, a forger's), for `sub`, for the agents, for 5 minutes, but
        as `claims` say (None: left out)."""
        now = int(time.time())
        said = {"iss": ISSUER, "sub": sub, "aud": AUDIENCE, "iat": now, "exp": now + 300, **claims}
        return jwt.encode({name: value for name, value in said.items() if value is not None},
                          key or self.keys[kid], algorithm="RS256", headers={"kid": kid})

    def bearer(self, sub: str = "ann") -> dict[str, str]:
        """A call's headers, its token `sub`'s."""
        return {"Authorization": f"Bearer {self.token(sub)}"}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@functools.cache
def issuer() -> Issuer:
    """The tests' issuer: one a process."""
    return Issuer()


def settings(sessions: Path | str | None = None, grace_s: float | None = None) -> dict[str, str]:
    """The tests' platform's settings, in the contract's names (a deploy folder's platform.env): its identity provider
    the tests' issuer; its sessions store `sessions` (a folder, or an S3's URI), where one's given; its default model
    AGENT_MODEL's (provider/id), else Haiku."""
    model = os.environ.get("AGENT_MODEL", "anthropic/claude-haiku-5-5").partition("/")[2]
    return {"IDENTITY__ISSUER": ISSUER, "IDENTITY__JWKS": issuer().jwks, "IDENTITY__AUDIENCE": AUDIENCE,
            "INGRESS__HOST": "127.0.0.1",
            "MODELS__DEFAULT__ACCESS": "anthropic", "MODELS__DEFAULT__ID": model,
            "MODELS__ANTHROPIC__PROVIDER": "anthropic", "MODELS__ANTHROPIC__CREDENTIALS": "env:ANTHROPIC_API_KEY",
            **({"STORES__SESSIONS__S3": sessions} if isinstance(sessions, str) and sessions.startswith("s3://")
               else {"STORES__SESSIONS__FILE": sessions if isinstance(sessions, str) else sessions.resolve().as_uri()}
               if sessions else {}),
            **({"OBJECTS__REGION": os.environ.get("AWS_REGION", "us-east-1"), "OBJECTS__CREDENTIALS": "keys"}
               if isinstance(sessions, str) and sessions.startswith("s3://") else {}),
            **({"LIFECYCLE__GRACE_S": str(grace_s)} if grace_s is not None else {})}


def platform() -> platforms.Platform:
    """The tests' platform, for an agent served in the test's own process."""
    return platforms.platform(settings())


def placed(folder: Path, framework: str, entry: str, *, grace_s: float | None = None,
           sessions: str | None = None) -> dict[str, str]:
    """One agent, `shop`, its folder written in `folder` (agents/shop: `framework`'s `entry`, needing its sessions),
    on the tests' platform, its sessions store `folder` (so its own part, `folder`/shop/sessions), or `sessions`
    (an S3's URI). What the place gives the process: the platform's settings and AGENT__FOLDER."""
    agent = folder / "agents" / "shop"
    agent.mkdir(parents=True, exist_ok=True)
    (agent / "agent.yaml").write_text(yaml.safe_dump({"build": {"entry": entry}, "needs": {"sessions": {}}}))
    (agent / "agent.env").write_text(f"BUILD__FRAMEWORK={framework}\n")
    return {**settings(sessions or folder, grace_s), "AGENT__FOLDER": str(agent)}
