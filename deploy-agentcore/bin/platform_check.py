"""The platform's settings (platform.env, the contract's platform side: ../CONTRACT.md) checked: first as the contract
reads them, every rule it has; then against what's there, reached as an agent reaches it.

The same file in every deploy folder. Run by check.sh where an agent runs (deploy-local: a container on the
platform's network; deploy-eks: stock's pod; deploy-agentcore: anywhere, its addresses public), in stock's image
(Python, PyJWT). On stdin: a person's token on the first line (empty where the place has no scripted person), then
the settings. NOT_REACHED in its environment: settings it can't reach from where it runs (deploy-agentcore's
DATABASE__ENDPOINT, in the VPC), which check.sh checks otherwise. Prints what it found; exits 1 with every problem said.
"""
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request

import jwt

GROUPS = {"PLATFORM", "IDENTITY", "INGRESS", "AGENTS", "LIFECYCLE", "MODELS", "OBJECTS", "STORES", "DATABASE",
          "TELEMETRY"}
ADDITIONS = {"TOOLS", "SANDBOXES", "GATEWAY"}  # the deploy folders', beyond the contract (../CONTRACT.md)
STORES = {"SESSIONS": {"S3", "POSTGRESQL"}, "WORKSPACES": {"S3"}}
SECRETS = ("env:", "file:", "aws-secret:")
problems: list[str] = []


def read(lines: list[str]) -> dict[str, str]:
    settings = {}
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, said, value = line.partition("=")
        if not said or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            problems.append(f"line {n}: not NAME=value")
        elif name in settings:
            problems.append(f"{name}: set twice")
        elif "${" in value:
            problems.append(f"{name}: values are literal, nothing expanded: not {value!r}")
        else:
            settings[name] = value
    return settings


def secret_ref(name: str, value: str) -> None:
    if not value.startswith(SECRETS) or value.partition(":")[2] == "":
        problems.append(f"{name}: a secret is named ({', '.join(one + '...' for one in SECRETS)}), not {value!r}")


def contract(settings: dict[str, str]) -> None:
    """The rules the contract reads the platform's side by."""
    def needed(name: str) -> str:
        if not settings.get(name):
            problems.append(f"{name} isn't set")
        return settings.get(name, "")

    for name in settings:
        if name.split("__")[0] not in GROUPS | ADDITIONS:
            problems.append(f"{name}: not a setting of the contract's, nor an addition's")
    for name in ("PLATFORM__NAME", "IDENTITY__ISSUER", "IDENTITY__JWKS", "IDENTITY__AUDIENCE"):
        needed(name)
    kind = needed("INGRESS__KIND")
    if kind and kind not in ("port", "path", "runtime"):
        problems.append(f"INGRESS__KIND is port, path or runtime, not {kind!r}")
    if kind in ("port", "path"):
        needed("INGRESS__HOST")
    for name in ("AGENTS__PORT", "INGRESS__REFUSAL_STATUS"):
        if settings.get(name) and not settings[name].isdigit():
            problems.append(f"{name} is a number, not {settings[name]!r}")
    needed("AGENTS__PORT")
    if settings.get("LIFECYCLE__GRACE_S"):
        try:
            float(settings["LIFECYCLE__GRACE_S"])
        except ValueError:
            problems.append(f"LIFECYCLE__GRACE_S is seconds, not {settings['LIFECYCLE__GRACE_S']!r}")

    accesses = {name.split("__")[1] for name in settings if name.startswith("MODELS__")} - {"DEFAULT"}
    for access in sorted(accesses):
        needed(f"MODELS__{access}__PROVIDER")
        credentials = settings.get(f"MODELS__{access}__CREDENTIALS", "")
        if credentials and credentials not in ("keys", "role"):  # keys: each agent's, given it at hosting
            secret_ref(f"MODELS__{access}__CREDENTIALS", credentials)
    if settings.get("MODELS__DEFAULT__ACCESS") or settings.get("MODELS__DEFAULT__ID"):
        access = needed("MODELS__DEFAULT__ACCESS").upper()
        model = needed("MODELS__DEFAULT__ID")
        allowed = [one for one in settings.get(f"MODELS__{access}__ALLOWED", "").split(",") if one]
        if access and access not in accesses:
            problems.append(f"MODELS__DEFAULT__ACCESS: no MODELS__{access}__PROVIDER")
        elif allowed and model not in allowed:
            problems.append(f"MODELS__DEFAULT__ID: {model} isn't among {access}'s allowed")

    objects = any(settings.get(f"OBJECTS__{one}") for one in ("ENDPOINT", "REGION", "CREDENTIALS"))
    if objects:
        needed("OBJECTS__REGION")
        if needed("OBJECTS__CREDENTIALS") not in ("keys", "role", ""):
            problems.append(f"OBJECTS__CREDENTIALS is keys or role, not {settings['OBJECTS__CREDENTIALS']!r}")
    if settings.get("OBJECTS__EXPIRES"):
        if not re.fullmatch(r"[1-9][0-9]*(,[1-9][0-9]*)*", settings["OBJECTS__EXPIRES"]):
            problems.append(f"OBJECTS__EXPIRES: days, comma-separated, not {settings['OBJECTS__EXPIRES']!r}")
        if not objects:
            problems.append("OBJECTS__EXPIRES: expiry, and no object storage (OBJECTS__REGION, OBJECTS__CREDENTIALS)")
    if settings.get("PLATFORM__REGISTRY") and not re.fullmatch(r"[a-z0-9.-]+(:\d+)?/[a-z0-9._/-]+",
                                                               settings["PLATFORM__REGISTRY"]):
        problems.append(f"PLATFORM__REGISTRY: <host>/<repository>, not {settings['PLATFORM__REGISTRY']!r}")
    if settings.get("DATABASE__ENDPOINT"):
        if not re.fullmatch(r"postgresql://[a-z0-9.-]+:\d+(\?sslmode=(require|verify-full))?",
                            settings["DATABASE__ENDPOINT"]):
            problems.append(f"DATABASE__ENDPOINT: postgresql://<host>:<port>[?sslmode=require|verify-full], "
                            f"not {settings['DATABASE__ENDPOINT']!r}")
        if settings.get("DATABASE__CREDENTIALS") not in ("keys", "role"):
            problems.append("DATABASE__ENDPOINT: a database, and DATABASE__CREDENTIALS isn't keys or role")
    elif settings.get("DATABASE__CREDENTIALS") and not any(name.endswith("__POSTGRESQL") for name in settings):
        problems.append("DATABASE__CREDENTIALS: credentials for no database (DATABASE__ENDPOINT)")
    for name, value in settings.items():
        parts = name.split("__")
        if parts[0] != "STORES":
            continue
        if len(parts) != 3 or parts[2] not in STORES.get(parts[1], set()):
            problems.append(f"{name}: a store is STORES__<SESSIONS|WORKSPACES>__<KIND>, its kinds "
                            f"{ {store: sorted(kinds) for store, kinds in STORES.items()} }")
        elif parts[2] == "S3":
            if not re.fullmatch(r"s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", value):
                problems.append(f"{name}: s3://<bucket>, an agent's part <bucket>/<agent id>; not {value!r}")
            if not objects:
                problems.append(f"{name}: an S3 store, and no object storage (OBJECTS__REGION, OBJECTS__CREDENTIALS)")
        elif parts[2] == "POSTGRESQL":
            if not re.fullmatch(r"postgresql://[^/\s]+/[A-Za-z0-9_]+", value):
                problems.append(f"{name}: postgresql://<host>/<database>; not {value!r}")
            if settings.get("DATABASE__CREDENTIALS") not in ("keys", "role"):
                problems.append(f"{name}: a database, and DATABASE__CREDENTIALS isn't keys or role")
    for name, value in settings.items():
        if name.split("__")[0] in ADDITIONS and name.endswith(("__CREDENTIALS", "__SSH_KEY")):
            secret_ref(name, value)


def answer(url: str, headers: dict | None = None, data: bytes | None = None) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers or {}), timeout=10) as said:
            return said.status, said.read()
    except urllib.error.HTTPError as said:
        return said.code, said.read()
    except OSError as failed:
        return 0, str(failed).encode()


def checked(token: str, issuer: str, jwks: str, audiences: list[str], claim: str) -> None:
    """A person's token checked as an agent checks it: signature, expiry, issuer; the audience in `aud`, or in
    `client_id` (Cognito's access tokens have no `aud`); the person's claim."""
    try:
        signing = jwt.PyJWKClient(jwks).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, signing.key, algorithms=["RS256"], issuer=issuer, options={"verify_aud": False})
    except Exception as refused:  # every way PyJWT refuses a token, said
        problems.append(f"a person's token, checked with the settings, refused: {refused}")
        return
    said = claims.get("aud", [])
    said = [said] if isinstance(said, str) else list(said)
    if not set(audiences) & set(said + [claims.get("client_id")]):
        problems.append(f"IDENTITY__AUDIENCE: a person's token is for {said or claims.get('client_id')}, "
                        f"not {audiences}")
    elif not claims.get(claim):
        problems.append(f"IDENTITY__USER_CLAIM: a person's token has no {claim}")
    else:
        print(f"identity: a person's token checked as an agent checks it: issuer, keys, audience, {claim}")


def there(settings: dict[str, str], token: str) -> None:
    """The settings against what's there, reached as an agent reaches it."""
    issuer, jwks = settings.get("IDENTITY__ISSUER", ""), settings.get("IDENTITY__JWKS", "")
    status, body = answer(f"{issuer}/.well-known/openid-configuration")
    if status != 200:
        problems.append(f"IDENTITY__ISSUER: its discovery document isn't there ({status})")
    else:
        found = json.loads(body)
        if found.get("issuer") != issuer:
            problems.append(f"IDENTITY__ISSUER: the provider says its issuer is {found.get('issuer')}")
        if found.get("jwks_uri") != jwks:
            problems.append(f"IDENTITY__JWKS: the provider's keys are at {found.get('jwks_uri')}")
        else:
            print(f"identity: {issuer} answers, its keys at IDENTITY__JWKS")
    audiences = [one for one in settings.get("IDENTITY__AUDIENCE", "").split(",") if one]
    claim = settings.get("IDENTITY__USER_CLAIM") or "sub"
    if not token:
        print(f"identity: no person is scripted at this place: the audience and {claim} not checked with a token")
    else:
        checked(token, issuer, jwks, audiences, claim)

    # S3's own, path-style, where the platform's object storage is AWS's.
    endpoint = settings.get("OBJECTS__ENDPOINT") or f"https://s3.{settings.get('OBJECTS__REGION')}.amazonaws.com"
    for name, value in settings.items():
        if name.startswith("STORES__") and name.endswith("__S3"):
            bucket = value.removeprefix("s3://")
            status, _ = answer(f"{endpoint}/{bucket}?list-type=2")
            if status == 403:
                print(f"{name}: {endpoint} answers, the bucket refused to anonymous calls")
            else:
                problems.append(f"{name}: an anonymous listing of {bucket} at {endpoint} answered {status}, not 403")

    telemetry = settings.get("TELEMETRY__ENDPOINT")
    if telemetry and telemetry != "runtime":  # OTLP over gRPC or HTTP: its port taking a connection
        found = re.fullmatch(r"https?://([^/:]+):(\d+)/?", telemetry)
        try:
            if not found:
                raise OSError("not http(s)://<host>:<port>")
            socket.create_connection((found[1], int(found[2])), 10).close()
            print(f"TELEMETRY__ENDPOINT: {telemetry} takes a connection")
        except OSError as failed:
            problems.append(f"TELEMETRY__ENDPOINT: {telemetry}: {failed}")

    database = re.fullmatch(r"postgresql://([^:]+):(\d+).*", settings.get("DATABASE__ENDPOINT", ""))
    if database:  # its port taking a connection, where it's reached from here
        if "DATABASE__ENDPOINT" in os.environ.get("NOT_REACHED", "").split(","):
            print("DATABASE__ENDPOINT: not reached from here; check.sh checks it")
        else:
            try:
                socket.create_connection((database[1], int(database[2])), 30).close()
                print(f"DATABASE__ENDPOINT: {database[1]}:{database[2]} takes a connection")
            except OSError as failed:
                problems.append(f"DATABASE__ENDPOINT: {database[1]}:{database[2]}: {failed}")

    for name, value in settings.items():  # a tool, or the gateway, answers for itself: an MCP call, by POST
        if name.startswith(("TOOLS__", "GATEWAY__")) and name.endswith("__URL"):
            status, _ = answer(value, {"Content-Type": "application/json",
                                       "Accept": "application/json, text/event-stream"},
                               b'{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}')
            if status == 401:
                print(f"{name}: {value} answers, refusing a call without a token")
            else:
                problems.append(f"{name}: {value} answered {status} to a call without a token, not 401")


token = sys.stdin.readline().strip()
settings = read(sys.stdin.read().splitlines())
contract(settings)
if not problems:
    print("platform.env: read as the contract reads it, nothing missing or wrong")
    there(settings, token)
if problems:
    sys.exit("platform.env:\n  " + "\n  ".join(problems))
