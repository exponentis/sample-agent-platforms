# The contract

What a platform offers the agents it hosts, and what an agent needs from it. Each folder here is a platform. An
agent is a container serving its loop over HTTP. Every resource the agent needs is the platform's, and the agent
only connects to it. The contract is how the two are matched before anything of an agent's is made.

It's taken from the Agent Platform sketch's design (its contract, in the names of its document), with what these
folders offer beyond it named as [additions](#additions), and [changes](#changed-here) the sketch's code hasn't
had yet.

Where it stands:
- **The platform's side**: each folder writes it and checks it. deploy-local and deploy-eks ran it, before the
  models, registry, database and expiry were added; deploy-agentcore is written, its run next.
- **The agent's side**: comes with agents, later.

## The platform's side: `platform.env`

Each folder's `bin/up.sh` writes `platform.env` into the folder from what it made, every time it runs. It holds no
secret and is never in git (an ignored file). `bin/down.sh` removes it with the platform. `bin/check.sh` checks it.

It's the hand-off from whoever makes the platform to whoever deploys agents onto it.

**Format**
- Flat `NAME=value`, `__` between levels.
- The value is the rest of the line, literal: no quotes, nothing expanded (a `${...}` in a value is refused). The
  file is written from what was made, so there's nothing to expand; Docker's `--env-file` reads it as it is. It's
  read, never sourced.
- Every name is in one of the contract's groups (`PLATFORM`, `IDENTITY`, `INGRESS`, `AGENTS`, `LIFECYCLE`,
  `MODELS`, `OBJECTS`, `STORES`, `DATABASE`, `TELEMETRY`) or in an addition's group of its own, named
  [below](#additions). Any other name is refused, so a misspelt setting is seen, not ignored.
- A slot the place doesn't fill has no settings at all, never an empty one, so the contract refuses an agent that
  needs it.

| Settings | Offers | The check refuses |
|---|---|---|
| `PLATFORM__NAME`, `__NETWORK`, `__REGISTRY`, `__SUBNETS`, `__SECURITY_GROUP` | The platform's name; its services' network, where it has one; the agents' image repository, where images are pushed; the subnets and security group of an agent placed in the platform's network to reach its database (AgentCore's VPC mode). For deploying; no agent reads them | no name; a network that isn't there; a registry not `<host>/<repository>`, or not there |
| `IDENTITY__ISSUER`, `__JWKS`, `__AUDIENCE`, `__USER_CLAIM` | Whose tokens agents accept: the issuer, its keys, the audience (comma-separated), the claim naming the person (`sub` by default) | any of the first three missing; an issuer whose discovery document says another issuer or other keys; a person's token that fails the check an agent makes (signature, issuer, audience) or lacks the claim |
| `INGRESS__KIND`, `__HOST`, `__ORIGINS`, `__REFUSAL_STATUS` | The way in: `port` (each agent on a port of its own), `path` (one host, an agent at `/<id>`) or `runtime` (the place gives each agent its address); the host; the browsers' origins allowed to call agents; the status a refusal is answered with, where the place needs one | a kind of none of the three; no host for `port` or `path`; a status that isn't a number |
| `AGENTS__PORT` | The port an agent's server listens on in its container | missing, or not a number |
| `LIFECYCLE__GRACE_S` | How long a stopping agent waits for its runs | not seconds |
| `MODELS__<ACCESS>__PROVIDER`, `__CREDENTIALS`, `__ALLOWED`; `MODELS__DEFAULT__ACCESS`, `__ID` | The models agents may use: each access's provider; its key: `keys` (each agent's own, given it when it's hosted), named (below), or `role`; the models it allows; the default, which an agent naming none gets | an access with no provider; a key given as a value; a default of no access, or not among its allowed |
| `OBJECTS__ENDPOINT`, `__REGION`, `__CREDENTIALS`, `__EXPIRES` | Object storage by S3's API: its endpoint (none on AWS), region, and how an agent's credentials arrive: `keys` (made for it) or `role` (its own, from the place); the days after which an object tagged `expires=<days>` is removed, for each of the days given (`1,30`) | no region; credentials neither `keys` nor `role`; expiry not in days, or without object storage; a day the bucket has no rule for |
| `STORES__SESSIONS__S3`, `STORES__SESSIONS__POSTGRESQL`, `STORES__WORKSPACES__S3` | The stores, each in the kinds offered: `s3://<bucket>`, or `postgresql://<host>/<database>` | a store or kind not among these; a bucket with a prefix; an S3 store without object storage; a database store without `DATABASE__CREDENTIALS`; a bucket open to anonymous calls, or not there |
| `DATABASE__ENDPOINT`, `__CREDENTIALS` | The agents' Postgres, `postgresql://<host>:<port>` (`?sslmode=require` where TLS is required): each agent a database of its own and a user owning it, made when it's hosted; how that user's credentials arrive: `keys` (a password made for it) or `role` (IAM authentication) | another form; credentials neither, where a database or a database store is offered; credentials for no database; a server not taking a connection |
| `TELEMETRY__ENDPOINT` | Where agents send traces and logs (OpenTelemetry); `runtime` where the place sends them itself | one that doesn't answer |

**Secrets.** A secret is never a setting's value. A setting names where the secret is, a SecretRef:
- `env:NAME`: the agent's environment, filled by its deploy.
- `file:/path`: a file mounted into its container.
- `aws-secret:<ARN>`: Secrets Manager, read with the agent's role as it starts.

`check.sh` also refuses a file holding the value of any secret the folder made.

The check is in two parts: `bin/platform_check.py`, run in a container on the platform's network, and the steps
around it in `bin/check.sh`. deploy-local's `bin/platform_check_test.sh` gives the checker a wrong case for each rule
and expects each refused, saying why.

## The rules agents are held to

They come into force when agents are deployed, by each agent's access to the platform. The platform makes what they
rest on.

- **Its part of a store.** In a bucket, `<bucket>/<agent id>/`, the agent first, each store's prefix under it
  (`<bucket>/<agent id>/sessions/`, `.../workspaces/`), so stores can share a bucket and the agent has one part
  in it: reading, writing, listing and deleting there, nothing else in the bucket, not even its listing. What the
  sessions store holds stays under `sessions/`: the sessions, in their framework's own layout; the durable runs'
  log, `sessions/runs/`; a session's events, under that session, `sessions/<session id>/events/`. In the database, a database of its own and a user
  of its own owning it, no other user let in. What's short-lived (a session's events, a file given a person) it tags
  `expires=<days>`, one of `OBJECTS__EXPIRES`'s days.
- **Its own identity**, `agent-<id>`, with one grant per thing it may reach, each made from a need:
  - its store's part;
  - the secret of its model's key, or invoking its model by `role`;
  - pulling its image, where images are pulled by role;
  - writing its traces, where that needs a grant.

  No grant, no reach: the object storage refuses anonymous calls, and IAM what no policy allows.
- **Callers' tokens** are checked by the agent's own server against `IDENTITY__*`: issuer, keys, expiry, audience
  (`aud`, or Cognito's `client_id`), and the person's claim. A session belongs to the person whose token opened it.
- **Its way in** is the only way to it. Locally it's published on the loopback alone, on a network of its own that
  the platform's services join. On EKS it's in private subnets, letting in the load balancer alone. On AgentCore
  it's its runtime's address, each session in a microVM of its own.

## The agent's side (with agents, later)

None of this is in these folders yet.

- **`agents/<id>/agent.yaml`** says what the agent is and needs:
  - `build`: its entry (`module:name`), its framework, its Python;
  - `needs`: `sessions` (its part of the sessions store, in a kind its framework keeps sessions in), `workspace`, a
    `model`.
- **`agents/<id>/<place>.env`** is how it runs at a place: its port where the way in is `port`, its size, its
  replicas.

`contract(platform, agent, placement)` gives the agent's **wiring**, or refuses with every need the platform doesn't
meet, each said. An agent naming no model gets the platform's default; with no default, it's refused ("needs a
model: the platform offers none"): every hosted agent calls a model, and its model is the platform's. The wiring holds:
- its parts of the stores;
- its model;
- its address;
- its identity and grants;
- where its traces go.

It runs at deploy, before anything is made, and again as the agent starts. The wiring's digest, handed to the agent
as `DEPLOY__WIRING`, makes the agent stop if what reached it differs from what the plan saw.

## Additions

What these folders offer beyond the contract, under groups of their own: `TOOLS`, `SANDBOXES`, `GATEWAY`. No need of an
agent's is matched to them yet. An agent using one is given its secrets by its own deploy, by the names the settings
give.

| Settings | Addition | Where |
|---|---|---|
| `TOOLS__<TOOL>__URL`, `__SCOPE`, `__CLIENT`, `__CREDENTIALS` | An MCP tool server that answers for itself as an OAuth resource server (stock): its address, the scope a token needs, the client an agent asks for tokens with, that client's secret | deploy-local, deploy-eks |
| `TOOLS__<TOOL>__PROVIDER` in place of `__CREDENTIALS` | The same tool where the token vault holds the client: the credential provider's name, which an agent's runtime asks for a token | deploy-agentcore (stock a runtime of its own) |
| `SANDBOXES__URL`, `__NETWORK`, `__CREDENTIALS`, `__SSH_KEY`, `__HOST_KEY` | A sandbox per session, reached by ssh: the maker's address, its network, the maker's key, the agents' ssh key, the sandboxes' host key (public) | deploy-local |
| `SANDBOXES__NAMESPACE`, `__TEMPLATE`, `__SSH_KEY`, `__HOST_KEY` | The same, made by agent-sandbox: the sandboxes' namespace and template, the agents' ssh key, the host key (public) | deploy-eks |
| `GATEWAY__URL` | On a person's behalf: AgentCore's gateway, its Cedar policies deciding each call, the token vault's exchange | deploy-agentcore |

`check.sh` reaches each one. A tool, and the gateway, must refuse a call without a token (401). The sandbox must be
made, reached by ssh with its host key checked, and removed.

## Changed here

Where this contract differs from the sketch's (its design and `src/platforms.py`); noted in the sketch's README, to
bring there. Here, `agent-server/common/platforms.py` (the sketch's, copied) has every one of them. Fixes to its code:

1. **Store settings in the document's names**, `STORES__<NAME>__S3` and `__POSTGRESQL`. The sketch's code still
   reads `STORES__SESSIONS__URI`: given these folders' settings it finds no store, and refuses every agent that
   needs sessions. With the old name added, both of its sample agents are wired (tried on deploy-local's settings).
2. **An agent left with no model is refused**, not wired with none (above).
3. **The groups listed; any other name refused.** The sketch's code ignores names it doesn't know.
4. **Values literal.** The sketch's own `platform.env` refers to other settings (`${...}`), which its reader
   expands.

Additions to its design, for what v2's platforms gave agents:

5. **The agent first in a bucket**, each store under its part (above), so one bucket holds every store.
6. **`DATABASE__ENDPOINT`**: a database per agent on the platform's Postgres, its own data, apart from the stores.
7. **`MODELS__<ACCESS>__CREDENTIALS=keys`**: each agent's own key, given it when it's hosted.
8. **`OBJECTS__EXPIRES`**: expiry by tag.
9. **`PLATFORM__REGISTRY`, `__SUBNETS`, `__SECURITY_GROUP`**, for deploying.

## What each place offers

`platform.env` as each folder writes it. A dash is a slot the place doesn't fill.

| Setting | deploy-local | deploy-eks | deploy-agentcore |
|---|---|---|---|
| `PLATFORM__NETWORK` | `<NAME>_default` | none: the VPC | none |
| `PLATFORM__REGISTRY` | — (images built on this machine) | ECR, `<NAME>-agents` | the same |
| `PLATFORM__SUBNETS`, `__SECURITY_GROUP` | — | — (pods are in the cluster's network) | the private subnets and the runtimes' group |
| `IDENTITY__*` | Keycloak's realm; audience `<NAME>-agents`; `sub` | Cognito's user pool, or your own provider; audience the people's client; `sub` | the same |
| `INGRESS__ORIGINS` | `CLIENT_URL`'s origin | `CALLBACK_URLS`' origins | the same |
| `INGRESS__KIND` | `port`, on `127.0.0.1` | `path`, on the load balancer's address (HTTP: no domain yet) | `runtime`; `INGRESS__REFUSAL_STATUS=200` (AgentCore answers an agent's error status as 424, without its body) |
| `AGENTS__PORT` | `8080` | `8080` | `8080` |
| `LIFECYCLE__GRACE_S` | `8` (Docker stops after 10 s) | `25` (a pod is killed 30 s after its SIGTERM) | — (AgentCore stops a session on its own terms) |
| `MODELS__*` | Anthropic, `keys`; `MODELS_ALLOWED` and `MODEL_DEFAULT` from deploy.env | the same | the same |
| `OBJECTS__*` | SeaweedFS, `keys`; no `EXPIRES` | S3, `role`; `EXPIRES=1,30` | the same as EKS |
| `STORES__SESSIONS__S3`, `STORES__WORKSPACES__S3` | `s3://<BUCKET>`, both | `s3://<NAME>-agents-<account>`, both | the same |
| `STORES__SESSIONS__POSTGRESQL` | — | — | — |
| `DATABASE__*` | `postgresql://postgres:5432`, `keys` | Aurora's endpoint, TLS, `keys` | the same, reached from a runtime in the VPC |
| `TELEMETRY__ENDPOINT` | — | `http://traces.default.svc:4317`, the collector, to X-Ray | `runtime`, where the account's Transaction Search is on; else — |
| Additions | stock, sandboxes | stock, sandboxes | stock, the gateway and token vault |

**Not here, each said:**
- **Telemetry locally** (v2: Laminar, when keyed): left for now (2026-12-03).
- **Expiry locally**: SeaweedFS keeps a tag rule but didn't apply one (tried with a past date: the tagged object
  was still there after 90 s), so it isn't offered.
- **Traces on AgentCore** need Transaction Search, a one-time step for the whole account and region
  (deploy-agentcore's README); until then, no `TELEMETRY__ENDPOINT` there.
- **The Lambda MicroVM sandbox** (v2's second sandbox on EKS and AgentCore): left out; every place has a sandbox of
  its own (the maker; agent-sandbox; AgentCore's Code Interpreter, granted when an agent is hosted).
- **A sessions database** (`STORES__SESSIONS__POSTGRESQL`): not offered; the frameworks here keep sessions in S3.
- **Agents kept apart**, as the rules above say: each agent on a network of its own locally (today agents join the
  platform's networks); private subnets on EKS (today public: the `agents` namespace's network policy lets in the
  load balancer alone, which has subnets of its own); HTTPS on EKS, which needs a domain.

**Made when an agent is hosted** ([deploy-agents](deploy-agents/README.md), `platform.host(agent)`: an agent's
deploy folder per platform), each from what the agent needs. Made today: its model key's secret (a secrets file
locally), its identity or role with its grant to its part of the bucket, its way in (a published port; a runtime;
on EKS, a rule at `/<agent id>` on the load balancer and its pods in the `agents` namespace).
Not yet: its database and user, its workspaces, its AgentCore Memory, its Code Interpreter grant.

**Store kinds in code alone**: `agent-server/common/platforms.py` also reads `STORES__<NAME>__FILE` (`file://<folder>`,
a folder of the agent's own machine), for the server's tests. No place offers it.
