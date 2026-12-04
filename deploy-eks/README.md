# deploy-eks

The agent platform on Amazon EKS, from an empty AWS account. Everything it needs is in this folder: Terraform for the
AWS resources, Kubernetes manifests, the two images' sources, and the scripts that run them in order. It needs nothing
else of the project it came from; copy it anywhere.

It makes the platform alone. Agents are deployed into it afterwards, each as a deployment of its own.

## What it makes

| Stack | What | Kept by `down.sh` |
|---|---|---|
| `foundation/` | ECR repositories `<name>-stock` and `<name>-sandbox`; a VPC with two public subnets, an internet gateway and a route; the security group `<name>-postgres` (no rules: the platform adds 5432 from its cluster) | yes |
| `identity/` | Cognito: a user pool (Essentials), a domain with managed login, the scope `stock/call`, the agents' client (client credentials, token exchange) and the people's client (authorization code). Optional: `IDENTITY=own` takes your OpenID Connect provider | yes |
| `platform/` | The EKS cluster `<name>-eks` in Auto Mode; IAM roles for the cluster, the nodes and three Pod Identity associations; the metrics-server and EFS CSI driver add-ons; an EFS file system; an application load balancer for callers; 5432 into the Postgres group from the cluster. It also renders the manifests into `out/k8s/` | no |
| in the cluster | Storage classes (EBS default, EFS shared); network policies enforced; KEDA 2.21.0; agent-sandbox 1.0.11; the sandbox's namespace, template, network policy, role and admission policy; the services `stock` (MCP server, port 8001) and `traces` (OpenTelemetry collector to X-Ray, port 4317) | no |

## What's in the folder

```
deploy.env.example   settings: copy to deploy.env
bin/up.sh            the platform up, start to finish (safe to run again), ending with check.sh
bin/check.sh         the platform used as an agent uses it: stock with a token, a session's sandbox
bin/mcp_check.py     its calls to stock, run in stock's pod
bin/down.sh          the platform down; --all for the foundation and identity provider too
bin/removes.sh       what down.sh (or down.sh --all) would take away, one line each
bin/status.sh        what's up
bin/lib.sh           shared by the scripts
foundation/          Terraform
identity/            Terraform (Cognito)
platform/            Terraform
k8s/                 manifest templates, rendered by platform/ into out/k8s/
k8s/vendor/          KEDA's and agent-sandbox's release manifests, as published, with SHA256SUMS
images/stock/        the stock MCP server: stock.py, its token check, Dockerfile, locked requirements, lock.sh
images/sandbox/      the per-session sandbox: an OpenSSH server, Dockerfile, sshd.sh
```

Made as it runs, never in git: `deploy.env`, each stack's `terraform.tfstate`, `out/` (the rendered manifests and
`out/kubeconfig`), and the sandbox's ssh keys in `KEYS_DIR` (default `~/.deploy-eks/<name>`, outside this folder).
`identity/terraform.tfstate` holds the agents' client secret: `up.sh` makes it readable by you alone; keep it as you
would that secret.

## Prerequisites

- An AWS account, and credentials for the AWS CLI v2 allowed to make EKS, EC2 (VPC, security groups), IAM roles,
  EFS, Elastic Load Balancing, ECR and Cognito. Whoever runs `up.sh` becomes the cluster's admin.
- Terraform 1.11 or later, kubectl, Docker running with buildx, `ssh-keygen`, bash.
- Network access to the Terraform registry, ECR, Docker Hub (the images' Python base) and PyPI (the stock image's
  dependencies, hash-checked).
- No secret to provide with `IDENTITY=cognito`: the scripts make Cognito's and the sandbox's keys. With
  `IDENTITY=own`: the agents' client secret for `check.sh` (typed, or `AGENTS_CLIENT_SECRET`), and your provider set
  up as [what you provide](../README.md#what-you-provide) says.

## Deploy

```bash
cp deploy.env.example deploy.env     # then fill it in: NAME, AWS_REGION, ZONE_IDS, IDENTITY ...
bin/up.sh
```

`up.sh` runs eleven steps, each printed as it starts:

1. **Foundation**: `terraform apply` in `foundation/`.
2. **Identity provider**: `terraform apply` in `identity/` (skipped with `IDENTITY=own`).
3. **Images**: signs Docker in to ECR, then builds `images/stock` and `images/sandbox` for linux/amd64 and
   linux/arm64 and pushes them with `STOCK_TAG` and `SANDBOX_TAG`. A tag already in ECR isn't built again.
4. **Sandbox keys**: two ed25519 key pairs in `KEYS_DIR`, made once: the sandbox's host key and the agents' key.
5. **Platform**: `terraform apply` in `platform/`, its variables taken from the foundation's and identity's outputs.
   Some 15 minutes the first time. It writes the manifests into `out/k8s/`.
6. **kubectl**: `aws eks update-kubeconfig` into `out/kubeconfig`.
7. **Storage and network policies**: `out/k8s/storage.yaml` and `out/k8s/network-policy.yaml` applied.
8. **KEDA and agent-sandbox**: `k8s/vendor/` checked against `SHA256SUMS`, applied, and waited on.
9. **Sandbox and services**: `out/k8s/sessions.yaml` applied; the Secret `<name>-eks-env` made from the keys (piped
   to kubectl, never written to a file); `out/k8s/services.yaml` applied; `stock` and `traces` waited on.
10. **Credentials**: each of their pods checked for its role's credentials, which Pod Identity puts in its
   environment. A pod made before its association took effect has none: restarted, once.
11. **Check**: `bin/check.sh`. A token of the agents' client from the issuer (client credentials, scope
   `stock/call`); in stock's pod, a call with no token refused (401), `stock_level S-1` answering "S-1: 4
   in stock", and `caller`; then a session's sandbox made from the template as an agent's run makes one, reached by
   ssh from a pod in the default namespace with the agents' key (its host key checked), and deleted with its volume.
   With `IDENTITY=own` it needs `AGENTS_CLIENT_ID` in `deploy.env`, and the secret from `AGENTS_CLIENT_SECRET` in the
   shell or typed.

It ends with the address callers use (`terraform -chdir=platform output -raw way_in`). Its listener answers 404 until
an agent adds its rule.

To use kubectl afterwards: `export KUBECONFIG=$PWD/out/kubeconfig`.

## What the agents get

`terraform -chdir=platform output` gives what an agent's deployment needs: the cluster's name and security group,
the listener its rule goes on, the EFS file system, and the services' addresses inside the cluster
(`STOCK_MCP_URL=http://stock:8001/mcp`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://traces:4317`). With Cognito, the agents'
client: `terraform -chdir=identity output agents_client_id`, and its secret with `-raw agents_client_secret`. An
agent reaches its sandbox by ssh with the agents' key (`KEYS_DIR/sandbox_agents`), trusting the host key
(`KEYS_DIR/sandbox_host.pub`) under `*.<name>-eks-sandbox.svc.cluster.local`.

A person to sign in with, in Cognito (the password typed, not on the command line; changed at first sign-in):

```bash
POOL=$(terraform -chdir=identity output -raw user_pool_id)
read -rs "TEMP?Temporary password: "; echo     # bash: read -rsp "Temporary password: " TEMP; echo
aws cognito-idp admin-create-user --user-pool-id $POOL --username tester --message-action SUPPRESS \
  --temporary-password "$TEMP" > /dev/null; unset TEMP
```

## Status and teardown

```bash
bin/status.sh
bin/check.sh         # the platform used as an agent uses it, again
bin/removes.sh       # what bin/down.sh would take away (--all: what bin/down.sh --all would)
bin/down.sh          # the platform; the foundation, identity provider and images stay
bin/down.sh --all    # everything
```

`down.sh` refuses while anything but the platform runs in the cluster's default namespace: take the agents down
first. It deletes what runs in the cluster (the sandboxes and their volumes with their namespace), then destroys the
platform's stack. With `--all`, the identity provider (its users with it) and the foundation (the images with their
repositories). EKS releases its network interfaces some minutes after the cluster is gone; if the foundation's
destroy fails on a subnet still in use, run `bin/down.sh --all` again. The keys in `KEYS_DIR` are left for you to
delete.

## Costs

While the platform is up: the EKS cluster ($0.10 an hour), Auto Mode's nodes (EC2, sized to what's scheduled, plus
Auto Mode's fee on them), the load balancer, and the nodes' public IPv4 addresses. The foundation costs only the
images' storage in ECR. Cognito's Essentials plan charges by monthly active user. EFS empty costs nothing. Take the
platform down when it isn't used.

## Changing it

- **An image**: change it, give it a new tag in `deploy.env`, run `bin/up.sh`.
- **The stock image's dependencies**: change `images/stock/requirements.in`, run `images/stock/lock.sh` (uv, in
  Docker), then a new tag.
- **KEDA or agent-sandbox**: put the new release's manifests in `k8s/vendor/`, update `SHA256SUMS`
  (`shasum -a 256 *.yaml > SHA256SUMS`) and the file names in `bin/up.sh`.
- **Terraform's providers**: each stack's `.terraform.lock.hcl` pins them; `terraform providers lock` to change.

## Run on AWS

Run from an empty start on 2026-12-03 (us-east-1): up in some 27 minutes, every step passing, then `bin/check.sh`
passing. Seen there, which the generated deployment's runs hadn't shown: the agents' Cognito client made by the Cloud
Control provider (below) and its token taken; Auto Mode's first node started for the add-ons' pods (the EFS add-on
said "DEGRADED: no nodes" for some minutes, its pods already running: AWS's status behind, not a fault); the EFS
driver running there; a sandbox made from the template under the admission policy, reached by ssh from the default
namespace with the network policy enforced.

Since that run, stock answers for itself (Differences, below), and `bin/check.sh` asks for its 401: checked offline,
the stock image with Cognito-shaped tokens, not yet on EKS.

## Known gaps

**No Postgres, no object storage.** Only a security group for a Postgres made elsewhere, and EFS, a file system
shared by every pod given it.

**No memory or CPU limit on a sandbox.** The template sets none: one session's sandbox can take what its node has,
from the others there.

## Differences from the generated deployment

- The stock server runs on an image of its own (Python, `mcp`, PyJWT: `images/stock`) instead of the whole agents'
  base image. Its code is the same file.
- The Cognito pool and the network are Terraform here, where they were made by hand with the AWS CLI. The network
  has its own route table instead of the VPC's main one.
- The agents' Cognito client is made by AWS's Cloud Control provider (`awscc`): the AWS provider (6.75) doesn't take
  `ALLOW_TOKEN_EXCHANGE_DELEGATION`, which Cognito's token exchange with an actor needs. The rest of the pool is the
  AWS provider's.
- stock is given its own address and the scope it asks for (`STOCK_RESOURCE`, `STOCK_SCOPES`), as deploy-local's
  is, so it answers for itself as an OAuth resource server: a call without the issuer's token for the agents' client
  is refused (401), one without `stock/call` too (403). The generated deployment's checked a token in `caller` alone,
  and `stock_level` answered anyone inside the cluster; this folder did too until 2026-12-03.
- KEDA's and agent-sandbox's manifests are in the folder, checked by hash, instead of fetched from GitHub at deploy.
- Every resource is tagged `deploy-eks=<name>`; the repositories' tags are immutable and scanned on push.
