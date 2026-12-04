# deploy-agents

An agent hosted on a platform: `platform.host(agent)`. A platform is two things. One is what's built once and
shared, made by a deploy folder's `bin/up.sh`, with `platform.env` saying where it is. The other is what's made for
each agent as it's hosted. Here an agent on a platform is a deploy folder of its own, in the same shape as the
platforms' folders, so [deploy-ui](../deploy-ui/README.md) runs it as it runs any: Up, Check, Status, Down, Down
--all. The console knows nothing of agents.

| Folder | The agent, on |
|---|---|
| `deploy-strands-shop-local` | strands-shop on deploy-local |
| `deploy-openhands-shop-local` | openhands-shop on deploy-local |
| `deploy-strands-shop-agentcore` | strands-shop on deploy-agentcore |
| `deploy-openhands-shop-agentcore` | openhands-shop on deploy-agentcore |
| `deploy-strands-shop-eks` | strands-shop on deploy-eks |
| `deploy-openhands-shop-eks` | openhands-shop on deploy-eks |

A new one, for any agent in [agents/](../agents/README.md) and any platform folder (a folder in git; its steps the
same in every agent's folder):

```bash
python3 deploy-agents/deploy_agent.py new deploy-local strands-shop    # deploy-agents/deploy-strands-shop-local/
```

## An agent's deploy folder

| | |
|---|---|
| `deploy.env.example`, `deploy.env` | the agent (`AGENT`) and the platform's folder (`PLATFORM_FOLDER`). No secret |
| `bin/up.sh` | the agent wired to the platform as its `platform.env` says now, its pieces made, it started, then checked |
| `bin/check.sh` | wired again, then called as a caller calls it |
| `bin/status.sh` | what of it is up |
| `bin/removes.sh [--all]` | what `down.sh [--all]` would remove, one line each |
| `bin/down.sh [--all]` | stopped (on AgentCore, its runtime; on EKS, its rule, pods and target group); `--all`, its own pieces removed too. What it kept in the platform's bucket stays: the owner's to delete |
| `out/` | what its steps write, never in git: `wiring.env` (its values, the place among them), `agent.env` (its container's environment, no secret), its Terraform state where its place has one |

Each script is a step of `agent.sh`. **Wiring** is `deploy_agent.py wire`, run at the start of `up.sh` and
`check.sh`. It reads the platform's settings and the agent's folder and matches them by [the
contract](../CONTRACT.md). An unmet need stops it and is named, every one. Wired, it writes `out/`. `status`,
`removes` and `down` read the last wiring written, so they work with the platform gone.

The place is the platform's way in (`INGRESS__KIND`): `port`, this machine (deploy-local); `runtime`, AgentCore
(deploy-agentcore); `path`, EKS (deploy-eks), the agent at `/<agent id>` on the platform's load balancer.

## What's made for an agent

**Locally** (`places/local.sh`), beside deploy-local's shared pieces:
- its secrets, in `~/.deploy-agents/<platform>/<agent>.env` (0600, made once): its keys to S3, and its model's key;
- its identity in the platform's S3 (SeaweedFS), allowed `<bucket>/<agent id>/*` alone, not the bucket's listing;
- its image and its container, on the platform's network, published on the loopback at its `DEPLOY__PORT`.

**On AgentCore** (`places/agentcore.sh`; its Terraform, `places/agentcore/main.tf`):
- its image, for arm64, in the platform's registry, tagged `<agent>-<digest>`: a digest of its code, its adapter and
  the image's Dockerfile, so a change is a new tag;
- a secret of its own for its model's key. Terraform makes the secret; `up.sh` writes the key, so the key is never
  in Terraform's state;
- its role: its image pulled, its logs and traces written, its secret read, and `<bucket>/<agent id>/*` of the bucket
  alone;
- its runtime, in public mode: AgentCore checks each caller's token for one of the platform's clients
  (`IDENTITY__AUDIENCE`), then the agent's server checks it again.

**On EKS** (`places/eks.sh`; its Terraform, `places/eks/main.tf`), in the platform's cluster:
- its image, for amd64 (Auto Mode's general-purpose nodes are amd64 alone), tagged `<agent>-<digest>-amd64`;
- a secret of its own for its model's key, as on AgentCore;
- its role, given to its own ServiceAccount by Pod Identity: its traces written, its secret read, and
  `<bucket>/<agent id>/*` of the bucket alone. Not the platform's pods' role, which has the whole bucket;
- in the platform's `agents` namespace (Pod Security's restricted level; its network policy lets in the load
  balancer alone): its ServiceAccount, a Deployment of one replica, its Service;
- its way in: a target group and a rule at `/<agent id>` on the platform's listener, its pods registered by a
  TargetGroupBinding (Auto Mode's). Down takes the rule away first, then the binding.

The platform's pieces it's put among (cluster, namespace, VPC, listener) are deploy-eks's Terraform outputs, read by
its `bin/lib.sh` and kept in `out/cluster.env`.

**Its model's key** comes from `ANTHROPIC_API_KEY` in the environment: deploy-ui's, when the console was started
with it. In a terminal, the key is asked for where none is set. It's kept by the place and asked again only where
none is kept. On AgentCore, a key in the environment other than the kept one is written as the secret's new value.
It's never on a command line and never printed.

**`check.sh`** calls the agent the way a caller does. A call without a token must be refused (401). Then a person
asks "How many of S-1 are in stock?" and the agent must answer 4 with its tool. The person is the platform's test
person, pat: Keycloak's locally, Cognito's on AgentCore and EKS. With your own identity provider, set `PERSON_TOKEN`
to a person's token. The session must be kept in its part of the sessions store. Locally, its keys must also be refused
the bucket's listing and another agent's part; on EKS its role, from a pod of its image run as its ServiceAccount,
must be refused the same, and another agent's part to write.

Then `agent_check.py`, the same at every place, as pat: a stream, which must read the exchanges skill, call
`order_status` for A-1, give each call's result and text, and end with the result, answered with the skill's code;
the same session called again without a stream, which must remember A-1; the platform's second test person, sam,
naming that session, who must get one of their own, with nothing of A-1 in it; and another stream, which must read
the gift-wrap skill, call `stock_level` for S-1 and give the skill's price. A skill read is a tool call naming it,
whatever the framework calls its skills' tool. On a real model (the platform's default, Haiku), a few cents.

## Prerequisites

The platform up (its folder's `platform.env` there); Docker; Python 3 with PyYAML (`deploy_agent.py` reads
`agent.yaml`); on AgentCore and EKS also the AWS CLI, signed in, and Terraform 1.11 or later; on EKS,
kubectl.

## Verified (2026-12-04)

From deploy-ui, each agent's Up (its check last) on deploy-local and deploy-agentcore, both agents running at each
place at once. Status shown, and Down --all's confirmation listed what it would remove. Earlier, from a terminal:
strands-shop's Down --all locally.

Then on deploy-eks, from deploy-ui: each agent's Up and check, both running at once, the check whole: its health, a
call without a token refused, pat's call answered, `agent_check.py` (as pat, then sam), and its role from a pod of
its own (refused the bucket's listing, and another agent's part to list and write). `agent_check.py` also passed in
each agent's check on deploy-local. Not yet run on deploy-agentcore: `agent_check.py` in its check, and
`places/aws.sh` (the helpers moved out of `places/agentcore.sh`, unchanged).

## Known gaps

- **Locally, agents share the platform's network**: the contract has each on a network of its own.
- **On AgentCore, the agent's role isn't checked from inside**: that it's refused elsewhere in the bucket would take
  a call from its runtime. Locally its keys are checked, and on EKS its role, from a pod of its own.
- **Only what an agent needs today is made**: its sessions' part, its model's key, its identity. Not yet: a database
  and role in Postgres, its workspaces, AgentCore Memory, a sandbox's grant.
- **A local agent's port is its `DEPLOY__PORT`, chosen by hand**: nothing checks that no other agent has it (the
  second's Up would fail as Docker publishes it).
- **On EKS, one replica**: a session's calls are kept one at a time by its server's process, so two replicas could
  run one session's calls at once.
- **On EKS, plain HTTP and public subnets**: deploy-eks's own gaps (its README). The agents' network policy holds:
  the load balancer has subnets of its own.
