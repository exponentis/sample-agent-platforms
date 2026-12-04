# platform-deployments

The agent platform, made from nothing at three places, each by a folder of its own; agents hosted on it, each in a
folder of the same shape; and a page that runs them all:

| Folder | Makes the platform |
|---|---|
| [deploy-local](deploy-local/README.md) | on this machine, by Docker Compose |
| [deploy-eks](deploy-eks/README.md) | on Amazon EKS (Auto Mode), by Terraform, in an empty AWS account |
| [deploy-agentcore](deploy-agentcore/README.md) | on Amazon Bedrock AgentCore, by Terraform, in an empty AWS account |
| [deploy-agents](deploy-agents/README.md) | an agent hosted on a platform: a deploy folder per agent and platform (`deploy-agents/deploy-<agent>-<platform>`), its own pieces made beside the platform's shared ones |
| [deploy-ui](deploy-ui/README.md) | a page on this machine that runs the folders' scripts, the platforms' and the agents' alike |

And what the agents are made of:

| Folder | |
|---|---|
| [agents](agents/README.md) | the agents, each a framework's own: strands-shop (Strands), openhands-shop (OpenHands) |
| [agent-server](agent-server/README.md) | what every agent's container runs: the server, the invoke DSL, each framework's runner, the image, the tests |

Each folder stands alone: everything it needs is in it, nothing of another folder's or of the project they came
from; copy one anywhere. Each makes the platform alone; agents are hosted on it afterwards, by deploy-agents.

What a platform offers agents and what an agent needs are matched by [the contract](CONTRACT.md). Each folder
writes its platform's side, `platform.env`, and checks it.

Each was ported from the deployment the project generates for its example app, the shop: deploy-local from its
Compose deployment, deploy-eks from `shop-eks`, deploy-agentcore from its AgentCore one. A folder's README calls it
"the generated deployment" and says how the folder differs from it.

## A deploy folder

What every folder has, and what deploy-ui relies on (a new folder with the same is shown there as it is, beside
deploy-ui or one level inside a folder beside it, as an agent's are):

| | |
|---|---|
| `deploy.env.example` | its settings, copied to `deploy.env` (never in git) and filled in. No secret goes there |
| `bin/up.sh` | the platform up, start to finish; run again, it finishes one that stopped, and changes nothing that's up |
| `platform.env` | what the platform offers agents, in [the contract](CONTRACT.md)'s names; written by `up.sh` from what it made, never in git, removed by `down.sh` (a platform's folder; an agent's writes its wiring in `out/`) |
| `bin/check.sh` | `platform.env` checked against what's there, and the platform used as an agent uses it; `up.sh` runs it last |
| `bin/status.sh` | what's up |
| `bin/removes.sh [--all]` | what `down.sh [--all]` would take away, one line each |
| `bin/down.sh [--all]` | the platform down; `--all`: what it stands on too (the data locally; the foundation and identity provider on AWS) |
| `README.md` | what it makes, its prerequisites, its steps, what agents get, costs, what's verified, its known gaps |

`NAME` is the prefix of everything a folder makes: lower-case letters, digits and hyphens at every place (Compose's
project names, ECR's repositories and Cognito's domains take no capitals). Where a person's sign-in returns to is set
as each identity provider takes it: `CLIENT_URL` locally, one address (Keycloak allows any path under it, and calls
from it); `CALLBACK_URLS` on AWS, a JSON list of exact addresses (Cognito matches each whole).

Secrets are made, or read, where the scripts are run, never written into the folder: locally into `~/.deploy-local/
<name>`, the sandbox's ssh keys on EKS into `~/.deploy-eks/<name>`. Terraform's state stays beside its stack, never in
git; the identity stack's holds the agents' client secret and is made readable by you alone. No script prints a
secret or a token, or puts one on a command line. A script that needs a secret it can't read (an identity provider
of your own) asks for it, typed, or reads it from the shell's environment.

## What you provide

By default, no secret: every one is made by the scripts.

| | You provide | The scripts make |
|---|---|---|
| deploy-local | nothing | every password and key, into `~/.deploy-local/<name>` (0700): Postgres's admin, Keycloak's admin, the agents' client secret, the test person's password, S3's keys, the sandbox maker's key, the sandbox's ssh keys |
| deploy-eks, `IDENTITY=cognito` | an AWS sign-in for the CLI (its permissions in the folder's README) | Cognito and its clients, the agents' client secret kept in the identity stack's state (yours alone); the sandbox's ssh keys into `~/.deploy-eks/<name>` |
| deploy-agentcore, `IDENTITY=cognito` | an AWS sign-in for the CLI | Cognito and its clients, as above; `up.sh` hands the agents' client to AgentCore's token vault itself, as write-only values (kept in Secrets Manager, never in Terraform's state) |

**With an identity provider of your own** (`IDENTITY=own`, deploy-eks and deploy-agentcore), you provide:

- In `deploy.env`, none of it secret: its issuer (`ISSUER`), its keys (`JWKS`: the `jwks_uri` of
  `<issuer>/.well-known/openid-configuration`), and its clients' ids: `AUDIENCE` (stock's), `AGENTS_CLIENT_ID` and
  `PEOPLE_CLIENT_ID` on EKS, `AGENTS_CLIENT_ID` and `PEOPLE_CLIENT_ID` on AgentCore. The people's client's id is what
  a person's token to an agent carries: the contract's `IDENTITY__AUDIENCE`.
- The agents' client secret, typed when a script asks for it, or `AGENTS_CLIENT_SECRET` in the shell's (or
  deploy-ui's) environment. deploy-agentcore's `up.sh` and `down.sh` need it (the token vault holds it); deploy-eks's
  `check.sh` alone.

And at your provider, made beforehand, as the Cognito stacks make them (`identity/main.tf` in either folder is the
reference):

- **A scope `stock/call`**, put in a token's `scope` claim when it's asked for.
- **The agents' client**: confidential (a secret); the client credentials grant, with `stock/call`; token exchange
  (RFC 8693), a person's token for one on their behalf, with `stock/call`. Its tokens say which client they're from in
  `client_id` (AgentCore's authorizer allows the agents' client by that claim) or in `aud`, which stock accepts.
- **The people's client**: the authorization code flow (with PKCE), its redirect address your client's.
- **A person** to sign in with, for a person's calls (AgentCore's gateway) or your own tests.

`check.sh` is how you know it's right: on EKS it takes a token of the agents' client and calls stock with it; on
AgentCore it calls stock through the runtime, whose authorizer checks the client and the scope.

## What an agent gets

In the contract's names, per place: [CONTRACT.md](CONTRACT.md#what-each-place-offers). Each row here is a slot,
named by the interface an agent uses; a place fills it or leaves it empty, and an empty one is said, not left out.

| Slot (interface) | deploy-local | deploy-eks | deploy-agentcore |
|---|---|---|---|
| Identity (OIDC tokens) | Keycloak, a realm of its own | Cognito (or your own OIDC provider) | Cognito (or your own OIDC provider) |
| Tools (MCP): stock | `http://stock:8001/mcp`; refuses a call without a token (401) | `http://stock.default.svc:8001/mcp`; the same | an AgentCore Runtime: its authorizer checks every call's token, then stock again |
| On a person's behalf (RFC 8693 token exchange) | the agents' client exchanges the person's token | the same | the gateway: Cedar policies decide each call, the token vault exchanges the token |
| Sandbox (ssh, one per session) | a container made by the sandbox maker, ssh with the agents' key | a pod from agent-sandbox's template, ssh from the agents' namespace | none |
| Relational (Postgres) | Postgres 17 | Aurora PostgreSQL Serverless v2 (17), private, paused when unused; 5432 from the cluster | the same, for a runtime in the VPC (AgentCore's VPC mode), with a NAT gateway for its way out |
| Objects (S3's API) | SeaweedFS, one bucket | an S3 bucket; an agent's own role (its ServiceAccount's, by Pod Identity) is allowed in it by its deploy, the platform's pods by the default service account's (EFS, a shared file system, is there too) | an S3 bucket; an agent's own role is allowed in it by its deploy |
| Traces (OpenTelemetry) | none: your own collector | a collector, to X-Ray | AgentCore Observability (a one-time account step, Transaction Search) |
| Models | Anthropic's, the allowed ones and a default named; each agent's own key, given it when it's hosted | the same | the same |
| Sessions and workspaces stores (S3) | in the bucket, each agent's under its own part, `<bucket>/<agent id>/` | the same | the same |
| Reached at | the loopback | an application load balancer, an agent at `/<agent id>` (404 until an agent adds its rule) | the runtime's and the gateway's addresses |
| Costs while up | none | the cluster, its nodes, the load balancer: take it down when unused; Postgres while a connection is open | by use, and the NAT gateway by the hour: take it down when unused; idle: the image, the user pool, the vault's secret |

The identity model is the same at every place. Two clients: the people's (the authorization code flow, a person
signing in) and the agents' (a secret: client credentials for the agent as itself, and token exchange for a token on a
person's behalf). A token is for stock when it has the scope `stock/call`. stock's `caller` tool says whom a call is
for and who acts for them, as its token says: a check that the right identity reached it. Each identity provider made
here adds a tests' client and two test people, `pat` and `sam`, for the checks (an agent's check calls it as pat,
then as sam naming pat's session): Keycloak's signs them in by password; Cognito's by AWS's admin call alone. A real person is made by hand (each folder's README).

## Isolation

What each place enforces, and what it doesn't.

**deploy-local** (one machine, Docker):
- Sandboxes are on a network of their own; stock, Postgres and Keycloak aren't on it, so a sandbox can't reach them.
  It can reach the internet, and the other sandboxes on its network (their sshd lets in the agents' key alone).
- The sandbox maker alone holds Docker's socket, and answers only callers with its key. A sandbox runs with
  `no-new-privileges` and a limit of processes; no limit of memory or CPU.
- Only Keycloak and S3 are published, on the loopback. S3 has one identity, the agents', limited to its bucket.

**deploy-eks** (a cluster in its own VPC):
- Sandboxes are pods in a namespace of their own, with no service account token and no service links. A
  NetworkPolicy (Auto Mode's controller turned on to enforce it) lets ssh in from the agents' namespace and the
  default one (the platform's check) alone, and out only DNS and public addresses: no private ones, no node
  metadata. So a sandbox reaches no other sandbox, nor stock, nor the cluster's services.
- An admission policy lets a Sandbox in only as the template has it. Each has its own 1Gi volume. No limit of memory
  or CPU on a sandbox.
- Agents run in the `agents` namespace: Pod Security's restricted level, and a NetworkPolicy letting in the load
  balancer alone, which has subnets of its own.
- AWS access by Pod Identity: one role for the default namespace's default service account, writing to X-Ray and
  reading and writing the bucket, which stock and the traces collector share; one each for the EFS driver and KEDA;
  and one for each agent hosted, its own ServiceAccount's, its part of the bucket alone.
- Postgres is in private subnets with no route out; its security group allows 5432 from the cluster alone, and
  nothing out. Every pod of the cluster passes that group, so what keeps an agent out of another's database is its
  role in Postgres; a sandbox's network policy keeps it from private addresses, Postgres among them. TLS required.

**deploy-agentcore** (AgentCore's microVMs):
- Each session runs in a microVM of its own, AgentCore's: ended after 60 s idle, 8 hours at most.
- The runtime's authorizer lets in only the agents' client's tokens with `stock/call`; the gateway's, only the
  people's client; a Cedar policy engine, enforcing, decides each call through the gateway.
- AWS access by an IAM role each for the runtime and the gateway. Neither is allowed in the bucket or Postgres.
- Postgres is in private subnets; its security group allows 5432 from the runtimes' group alone (`<name>-agentcore`,
  which takes nothing in), and nothing out. stock isn't in the VPC. TLS required.

## Known gaps

Each folder's README lists its own as well.

- **No agent's database or role is made by a platform**: an agent's own access to it makes them (the contract's
  rules).
- **deploy-eks: the way in is HTTP**, on the load balancer's own name: the contract's `path` way in is HTTPS on a
  domain, which needs one.
- **deploy-eks: the platform's pods have the whole bucket.** The default service account's role (stock, the traces
  collector, the checks) reads and writes all of it; an agent hosted by deploy-agents has a role of its own, its part
  alone.
- **deploy-agentcore: no sandbox.**
- **deploy-agentcore: one NAT gateway, in one zone**, and Postgres from a runtime in the VPC isn't checked.
- **deploy-agentcore: the gateway's path isn't checked.** `check.sh` calls stock as an agent does; a person's call
  through the gateway (its policies, the vault's exchange) needs a token of the people's client, the gateway's one
  allowed client; pat's is the tests' client's.
- **deploy-local: the sandboxes reach each other and the internet.** They share one network, with no policy on it;
  another sandbox's sshd still lets in the agents' key alone. On EKS a NetworkPolicy keeps them apart.
- **deploy-local and deploy-eks: no memory or CPU limit on a sandbox.** One session's sandbox can take what the
  machine or the node has, from the others. Locally a limit of processes alone; on EKS none set in the template.
- **deploy-local: no traces collector.**
- **Agents: locally on the platform's network; on deploy-eks one replica each, on public subnets** (deploy-agents'
  README).

## Running them

One place at a time on AWS, and down the same day it's done with: EKS costs while it's up whether used or not.
From deploy-ui, each folder's buttons; or from a terminal, in a folder: `bin/up.sh`, then `bin/down.sh --all` when
done. An agent's folder needs its platform up first; its model's key is `ANTHROPIC_API_KEY` in deploy-ui's
environment (started with it), or typed in a terminal. deploy-ui:

```bash
deploy-ui/page/build.sh           # once: the page, built with node in a container
python3 deploy-ui/server.py       # prints its address, with a token, once
```

Run from deploy-ui or a terminal, a folder's scripts are the same; deploy-ui adds no step of its own. Its runs have
no terminal: a script that asks for something typed fails there (deploy-ui's README).

The bucket, Postgres, the models' settings and the test person came after those runs: run on deploy-agentcore
(2026-12-03 and -04) and deploy-eks (2026-12-04), each folder's README. The second test person, sam: on deploy-local
and deploy-eks, not yet on deploy-agentcore.

Verified (2026-12-03): deploy-local up, check, down and down --all, from a terminal and from deploy-ui; deploy-eks up
from a terminal (27 minutes), its check on the live cluster, down --all from deploy-ui (7 minutes); deploy-agentcore up
from deploy-ui (7 minutes), its check, down --all from deploy-ui. 2026-12-04: both agents up and checked from
deploy-ui on deploy-local and deploy-agentcore, side by side; then deploy-eks up and checked from deploy-ui, and
both agents up and checked there, the fuller agent test included (deploy-agents' README).
