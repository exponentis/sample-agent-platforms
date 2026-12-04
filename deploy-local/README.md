# deploy-local

The agent platform on this machine, by Docker Compose, from nothing. Everything it needs is in this folder: the
Compose file, the identity provider's realm, the three images' sources, and the scripts that run them in order. It
needs nothing else of the project it came from; copy it anywhere.

It makes the platform alone. Agents are run beside it, each joining its networks. What it offers them is written
into `platform.env`, the platform's side of [the contract](../CONTRACT.md), and checked at each up.

## What it runs

| Service | What | Reached at |
|---|---|---|
| `stock` | The stock MCP server (Streamable HTTP). An OAuth resource server of its own: every call needs a token of the issuer's for `stock` with the scope `stock/call` (401 otherwise); its metadata says where tokens are had | `http://stock:8001/mcp`, inside |
| `postgres` | Postgres 17, for agents that keep something in it (a database and a role each, made by an agent's deploy) | `postgres:5432`, inside |
| `objects` | S3, by SeaweedFS: one identity, the agents', allowed in the bucket `BUCKET` alone | `http://objects.localhost:OBJECTS_PORT`, inside and on the loopback |
| `identity` | Keycloak, the realm `NAME`: the people's client (authorization code with PKCE), the agents' client (a secret; client credentials and RFC 8693 token exchange), `stock` (what stock's tokens are for), the tests' client (a person's password, for tests alone) and two test people, `pat` and `sam`. The scope `stock/call` puts `stock` in a token's audience, optional to the agents' client | `http://identity.localhost:IDENTITY_PORT`, inside and on the loopback: one issuer |
| `sandbox` | The sandbox maker: for a session it makes (or starts again) a container of the sandbox image, a volume of its own at `/workspace`, an ssh server letting in the agents' key alone. The one service holding Docker's socket; only callers with its key are answered | `http://sandbox:8080`, on the sandboxes' network |

Two networks: `NAME_default` (stock, postgres, objects, identity) and `NAME_sandbox` (the maker and the sessions'
sandboxes). An agent joins both. `*.localhost` resolves to the loopback on this machine.

## What's in the folder

```
deploy.env.example        settings: copy to deploy.env
platform.env              what the platform offers agents, the contract's names; written by up.sh (not in git)
compose.yaml              the five services
identity/realm.json.tmpl  the realm, its secrets filled in by up.sh
bin/up.sh                 the platform up, start to finish (safe to run again), ending with check.sh
bin/check.sh              platform.env checked; stock called as an agent calls it; a sandbox made, reached, removed
bin/platform_check.py     platform.env read as the contract reads it, then against what's there, from the network
bin/platform_check_test.sh  platform_check.py given a wrong case for each rule, each to be refused
bin/mcp_check.py          its MCP calls, run in stock's container
bin/sandbox_check.sh      its sandbox steps, run in a container on the sandboxes' network
bin/down.sh               the platform down; --all for its data too
bin/removes.sh            what down.sh (or down.sh --all) would take away, one line each
bin/status.sh             what's up
bin/lib.sh                shared by the scripts
images/stock/             the stock MCP server: stock.py, its token check, Dockerfile, locked requirements, lock.sh
images/sandbox/           a session's sandbox: an OpenSSH server, Dockerfile, sshd.sh
images/sandbox-maker/     the maker: sandbox_maker.py (Python's standard library alone), Dockerfile
```

## The secrets

`up.sh` makes them once, in `KEYS_DIR` (default `~/.deploy-local/<name>`, outside this folder, readable by you
alone), and reads them from there every time after:

- `secrets.env`: Postgres's admin password, Keycloak's admin password, the agents' client secret, the test people's password,
  S3's key id and secret, the sandbox maker's key.
- `sandbox_host`, `sandbox_agents` (and their `.pub`): the sandbox's ssh host key and the agents' key.
- `realm.json` and `s3.json`: the realm and S3's identity, written from `secrets.env` at each up, mounted read-only
  into Keycloak and SeaweedFS.

Nothing in this folder holds a secret, and none is put on a command line: Compose reads them from the environment,
Keycloak's admin CLI by name (`KC_CLI_PASSWORD`), the checks from stdin or a mounted file.

On Linux, Keycloak and SeaweedFS read `realm.json` and `s3.json` as their own users: give those users read access
(the files are 0600, yours). Docker Desktop (macOS, Windows) needs nothing.

## Prerequisites

Docker running, with Compose v2; bash, curl, openssl, ssh-keygen. Network access to Docker Hub and Quay (the
images: Postgres, SeaweedFS, Keycloak, Python) and PyPI (the stock image's dependencies, hash-checked). The two ports
free on the loopback.

No secret to provide: `up.sh` makes every one ([what you provide](../README.md#what-you-provide), at each
place).

## Deploy

```bash
cp deploy.env.example deploy.env     # then fill it in: NAME, the ports, CLIENT_URL, BUCKET
bin/up.sh
```

`up.sh` runs eight steps, each printed as it starts:

1. **Secrets**: made in `KEYS_DIR` if they aren't there; `realm.json` and `s3.json` written from them.
2. **Images**: `NAME-stock:local`, `NAME-sandbox:local`, `NAME-sandbox-maker:local`, built here.
3. **The sandboxes' network**, `NAME_sandbox`, made if it isn't there (it outlives `down.sh`, so a stopped sandbox
   starts again on it).
4. **Services**: `docker compose up --wait`: each one waited on till it's healthy. Keycloak imports the realm at its
   first start.
5. **The scope `stock/call`**, by Keycloak's admin CLI in its container, if it isn't there (an import that names a
   scope drops Keycloak's built-in ones, so it's made after), and given to the agents' client as optional.
6. **The bucket**, by SeaweedFS's shell, if it isn't there.
7. **The settings**, `platform.env`, written from `deploy.env` and what's made: the platform's side of
   [the contract](../CONTRACT.md), and the additions (stock, the sandboxes). No secret in it: a secret is named
   (`env:AGENTS_SECRET`), its value in `KEYS_DIR`.
8. **Check**: `bin/check.sh`.
   - The settings: no secret's value in them; read as the contract reads them; then against what's there, from the
     platform's network (`bin/platform_check.py` in a container of stock's image). The issuer's discovery document
     names the same issuer and keys. A token of `pat`'s, from the tests' client, passes the check an agent makes
     with them. The bucket refuses an anonymous call, and SeaweedFS's shell lists it. Stock refuses a call without
     a token.
   - Stock, with a token of the agents' client from Keycloak, inside the network: a call with no token refused
     (401), `stock_level S-1` answering "S-1: 4 in stock", and `caller`.
   - A sandbox made by the maker, reached by ssh with the agents' key (its host key checked against
     `sandbox_host.pub`), and removed.

`bin/platform_check_test.sh`, with the platform up, gives the checker a wrong case for each rule (an unknown
setting, no issuer, a way in of no kind, a secret's value in place of its name, an audience the tokens don't carry,
and so on) and expects each refused, saying why.

## What the agents get

`platform.env` says it in the contract's names, as an agent's deploy reads it:

```
PLATFORM__NETWORK=NAME_default
IDENTITY__ISSUER=http://identity.localhost:IDENTITY_PORT/realms/NAME
IDENTITY__JWKS=its keys   IDENTITY__AUDIENCE=NAME-agents   IDENTITY__USER_CLAIM=sub
INGRESS__KIND=port   INGRESS__HOST=127.0.0.1   INGRESS__ORIGINS=CLIENT_URL's origin   AGENTS__PORT=8080
LIFECYCLE__GRACE_S=8
OBJECTS__ENDPOINT=http://objects.localhost:OBJECTS_PORT   OBJECTS__REGION=us-east-1   OBJECTS__CREDENTIALS=keys
STORES__SESSIONS__S3=s3://BUCKET   STORES__WORKSPACES__S3=s3://BUCKET
MODELS__ANTHROPIC__PROVIDER=anthropic   MODELS__ANTHROPIC__CREDENTIALS=keys
MODELS__ANTHROPIC__ALLOWED=MODELS_ALLOWED   MODELS__DEFAULT__ACCESS=anthropic   MODELS__DEFAULT__ID=MODEL_DEFAULT
DATABASE__ENDPOINT=postgresql://postgres:5432   DATABASE__CREDENTIALS=keys
TOOLS__STOCK__URL, __SCOPE, __CLIENT, __CREDENTIALS=env:AGENTS_SECRET          (an addition)
SANDBOXES__URL, __NETWORK, __CREDENTIALS=env:SANDBOX_MAKER_KEY, __SSH_KEY, __HOST_KEY      (an addition)
```

No telemetry, expiry or sessions database: no settings for them, so an agent needing one is refused ([what's not
here](../CONTRACT.md#what-each-place-offers)). The models are Anthropic's, those deploy.env allows; each agent's key
is given it when it's hosted. In detail, with the secrets' places:

- Stock at `http://stock:8001/mcp`, and the issuer `http://identity.localhost:IDENTITY_PORT/realms/NAME`, the
  agents' client `NAME-agents` and its secret (`AGENTS_SECRET` in `secrets.env`).
- S3 at `http://objects.localhost:OBJECTS_PORT`, its keys `S3_KEY_ID` and `S3_SECRET`, the bucket `BUCKET`. One
  identity for every agent, made before the contract; the contract's `keys` are made for each agent, limited to
  its part `BUCKET/<agent id>/`, by its access, with agents (a known gap till then).
- Postgres at `postgres:5432` (its admin's password `POSTGRES_PASSWORD`, for making an agent's database and role).
- A session's sandbox from `http://sandbox:8080` (`SANDBOX_MAKER_KEY`), reached by ssh as `agent` with
  `sandbox_agents`, trusting `sandbox_host.pub` under the sandboxes' names (`NAME-sandbox-s-*`).
- People to sign in as: `pat` and `sam`, each with `USER_PASSWORD`. The test people's alone: make your own people in Keycloak's
  console (`http://identity.localhost:IDENTITY_PORT`, admin `admin`, `IDENTITY_ADMIN_PASSWORD`).

Traces: this platform has no collector. Point an agent's OpenTelemetry exporter at your own (Laminar, Jaeger, an
OpenTelemetry Collector).

## Status and teardown

```bash
bin/status.sh
bin/removes.sh       # what bin/down.sh would take away (--all: what bin/down.sh --all would)
bin/down.sh          # the services; the data (volumes, the sandboxes stopped) kept for the next up
bin/down.sh --all    # the data too: the volumes, the sandboxes and theirs, the sandboxes' network
```

The secrets in `KEYS_DIR` stay; delete the folder yourself once nothing needs them. A second up after `--all` starts
afresh with the same secrets.

## Changing it

- **Ports or name**: in `deploy.env`; after a change of `NAME` or `IDENTITY_PORT`, `bin/down.sh --all` first (the
  realm and the issuer are made from them).
- **The realm**: Keycloak imports `realm.json` at its first start alone; change the template, then `bin/down.sh
  --all` and `bin/up.sh`, or change it in Keycloak's console.
- **The stock image's dependencies**: `images/stock/requirements.in`, then `images/stock/lock.sh` (uv, in Docker).

## Known gaps

- **No traces collector** (above).
- **No expiry**: SeaweedFS keeps a tag rule but didn't apply one when tried, so `OBJECTS__EXPIRES` isn't offered
  here; a session's events and given files stay till removed.
- **One S3 identity for every agent**, the whole bucket theirs: an agent's own keys, limited to its part, come with
  agents' access ([the contract](../CONTRACT.md#the-rules-agents-are-held-to)).
- **Agents join the platform's networks**, so they reach each other; the contract has each on a network of its own
  that the services join, which comes with agents.
- **The sandboxes reach each other and the internet.** They share one network, `NAME_sandbox`, with no policy on it;
  another sandbox's sshd still lets in the agents' key alone. On EKS a NetworkPolicy keeps them apart.
- **No memory or CPU limit on a sandbox**, only one of processes: one session's sandbox can take what the machine
  has, from the others.

## Differences from the generated deployment

- The stock server and the maker run on images of their own (`images/stock`, `images/sandbox-maker`) instead of the
  whole agents' base image. Their code is the same files; the maker's is run as `sandbox_maker`.
- The secrets, the realm and S3's identity are made by `up.sh` into `KEYS_DIR`, where the shop's own scripts made
  them into `~/shop-keys`. The realm's clients are named after `NAME`; the test people's addresses are
  `pat@example.test` and `sam@example.test`. A realm imported before sam was there gets sam from `up.sh`.
- The ports, the bucket and the client's address are settings; S3 listens on `OBJECTS_PORT` inside too, so its
  address is one.
- The sandboxes' network is made by `up.sh` and kept by `down.sh`.
- `check.sh` is new: the platform checked end to end at each up.
- `platform.env` is new: what the platform offers, in the contract's names, written and checked at each up.
