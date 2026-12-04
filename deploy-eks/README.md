# deploy-eks

The agent platform on Amazon EKS, from an empty AWS account. Everything it needs is in this folder: Terraform for the
AWS resources, Kubernetes manifests, the two images' sources, and the scripts that run them in order. It needs nothing
else of the project it came from; copy it anywhere.

It makes the platform alone. Agents are deployed into it afterwards, each as a deployment of its own. What it offers
them is written into `platform.env`, the platform's side of [the contract](../CONTRACT.md), and checked at each up.

## What it makes

| Stack | What | Kept by `down.sh` |
|---|---|---|
| `foundation/` | ECR repositories `<name>-stock` and `<name>-sandbox`; a VPC with two public subnets, two more for the load balancer alone, an internet gateway and a route; the S3 bucket `<name>-agents-<account>` (nothing public); Postgres: the Aurora PostgreSQL Serverless v2 cluster `<name>-postgres` (17, 0 to 2 ACU, paused after 5 minutes unused, its admin's password in Secrets Manager, the Data API on) in two private subnets with no route out, behind the security group `<name>-postgres` (no rules: the platform adds 5432 from its cluster) | yes |
| `identity/` | Cognito: a user pool (Essentials), a domain with managed login, the scope `stock/call`, the agents' client (client credentials, token exchange) and the people's client (authorization code); an addition for the checks: two test people, `pat` and `sam`, and the tests' client signing them in by AWS's admin call alone (`ADMIN_USER_PASSWORD_AUTH`, no password to a public endpoint), their passwords made here and kept in the stack's state. Optional: `IDENTITY=own` takes your OpenID Connect provider, with no test person | yes |
| `platform/` | The EKS cluster `<name>-eks` in Auto Mode; IAM roles for the cluster, the nodes and three Pod Identity associations; the metrics-server and EFS CSI driver add-ons; an EFS file system; an application load balancer for callers, in its own subnets; 5432 into the Postgres group from the cluster; the bucket read and written by the default service account's role. It also renders the manifests into `out/k8s/` | no |
| in the cluster | Storage classes (EBS default, EFS shared); network policies enforced; KEDA 2.21.0; agent-sandbox 1.0.11; the sandbox's namespace, template, network policy, role and admission policy; the services `stock` (MCP server, port 8001) and `traces` (OpenTelemetry collector to X-Ray, port 4317) | no |

## What's in the folder

```
deploy.env.example   settings: copy to deploy.env
platform.env         what the platform offers agents, the contract's names; written by up.sh (not in git)
bin/up.sh            the platform up, start to finish (safe to run again), ending with check.sh
bin/check.sh         platform.env checked; stock with a token, the bucket, Postgres, a session's sandbox
bin/platform_check.py  platform.env read as the contract reads it, then against what's there, in stock's pod
bin/platform_check_test.sh  platform_check.py given a wrong case for each thing only this place shows, each refused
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

Made as it runs, never in git: `deploy.env`, `platform.env`, each stack's `terraform.tfstate`, `out/` (the rendered
manifests and `out/kubeconfig`), and the sandbox's ssh keys in `KEYS_DIR` (default `~/.deploy-eks/<name>`, outside this
folder). `identity/terraform.tfstate` holds the agents' client secret: `up.sh` makes it readable by you alone; keep it
as you would that secret.

## Prerequisites

- An AWS account, and credentials for the AWS CLI v2 allowed to make EKS, EC2 (VPC, security groups), IAM roles,
  EFS, Elastic Load Balancing, ECR, Cognito, S3 and RDS (Aurora), and to call the RDS Data API with the admin's
  secret (`rds-data:ExecuteStatement`, `secretsmanager:GetSecretValue`: `check.sh`); for the settings, to read a
  user pool's client (`cognito-idp:DescribeUserPoolClient`), the bucket's existence and expiry rules (`s3:ListBucket`,
  `s3:GetLifecycleConfiguration`) and the agents' repository (`ecr:DescribeRepositories`). Whoever
  runs `up.sh` becomes the cluster's admin.
- Terraform 1.11 or later, kubectl, Docker running with buildx, `ssh-keygen`, bash.
- Network access to the Terraform registry, ECR, Docker Hub (the images' Python base) and PyPI (the stock image's
  dependencies, hash-checked). The cluster pulls AWS's CLI image from ECR Public for `check.sh`.
- No secret to provide with `IDENTITY=cognito`: the scripts make Cognito's and the sandbox's keys. With
  `IDENTITY=own`: the agents' client secret for `check.sh` (typed, or `AGENTS_CLIENT_SECRET`), and your provider set
  up as [what you provide](../README.md#what-you-provide) says.

## Deploy

```bash
cp deploy.env.example deploy.env     # then fill it in: NAME, AWS_REGION, ZONE_IDS, IDENTITY ...
bin/up.sh
```

`up.sh` runs twelve steps, each printed as it starts:

1. **Foundation**: `terraform apply` in `foundation/`. Some 8 minutes the first time, Postgres most of it.
2. **Identity provider**: `terraform apply` in `identity/` (skipped with `IDENTITY=own`).
3. **Images**: signs Docker in to ECR, then builds `images/stock` and `images/sandbox` for linux/amd64 and
   linux/arm64 and pushes them with `STOCK_TAG` and `SANDBOX_TAG`. A tag already in ECR isn't built again.
4. **Sandbox keys**: two ed25519 key pairs in `KEYS_DIR`, made once: the sandbox's host key and the agents' key.
5. **Platform**: `terraform apply` in `platform/`, its variables taken from the foundation's and identity's outputs.
   Some 15 minutes the first time. It writes the manifests into `out/k8s/`.
6. **kubectl**: `aws eks update-kubeconfig` into `out/kubeconfig`.
7. **Storage, network policies and the agents' namespace**: `out/k8s/storage.yaml`, `out/k8s/network-policy.yaml`
   and `out/k8s/agents.yaml` applied.
8. **KEDA and agent-sandbox**: `k8s/vendor/` checked against `SHA256SUMS`, applied, and waited on.
9. **Sandbox and services**: `out/k8s/sessions.yaml` applied; the Secret `<name>-eks-env` made from the keys (piped
   to kubectl, never written to a file); `out/k8s/services.yaml` applied; `stock` and `traces` waited on.
10. **Credentials**: each of their pods checked for its role's credentials, which Pod Identity puts in its
   environment. A pod made before its association took effect has none: restarted, once.
11. **The settings**, `platform.env`, written from what's made: the platform's side of [the contract](../CONTRACT.md)
   (way in `path` on the load balancer's address, stop grace 25 s, S3 by `role`, telemetry at the collector), and the
   additions (stock, the sandboxes). No secret in it: a secret is named (`env:AGENTS_SECRET`).
12. **Check**: `bin/check.sh`. The settings first: no secret's value in them; with Cognito, the audience's clients
   (the people's and the tests') the user pool's, and pat signing in by the tests' client; read as the contract reads
   them and checked against what's there from stock's pod, where agents run (`bin/platform_check.py`): the issuer's
   discovery document names the same issuer and keys, the bucket refuses an anonymous call, the collector takes a
   connection, stock refuses a call without a token; and the bucket there. pat's token checked as an agent checks it
   (issuer, keys, audience, `sub`; with your own provider, no person is scripted, and it isn't). Then a token of the
   agents' client from the issuer (client credentials, scope `stock/call`); in stock's pod, a call with no token
   refused (401), `stock_level S-1` answering "S-1: 4 in stock", and `caller`; the bucket written, read and deleted
   under `check/` by a pod running as the default service account; Postgres answering `select 1` as its admin by the
   Data API (a paused one is woken, 3 minutes waited at most), then reached on 5432 from stock's pod; then a session's
   sandbox made from the template as an agent's run makes one, reached by ssh from a pod in the default namespace with
   the agents' key (its host key checked), and deleted with its volume. With `IDENTITY=own` it needs
   `AGENTS_CLIENT_ID` in `deploy.env`, and the secret from `AGENTS_CLIENT_SECRET` in the shell or typed.

It ends with the address callers use (`terraform -chdir=platform output -raw way_in`). Its listener answers 404 until
an agent adds its rule.

To use kubectl afterwards: `export KUBECONFIG=$PWD/out/kubeconfig`.

## What the agents get

`platform.env` says it in the contract's names, as an agent's deploy reads it ([what each place
offers](../CONTRACT.md#what-each-place-offers)). In detail, `terraform -chdir=platform output` gives what an agent's
deployment needs: the cluster's name and security group, the listener its rule goes on, the EFS file system, and the
services' addresses inside the cluster (`STOCK_MCP_URL=http://stock.default.svc:8001/mcp`,
`OTEL_EXPORTER_OTLP_ENDPOINT=http://traces.default.svc:4317`), and `agents_namespace`, where agents
run. With Cognito, the agents' client: `terraform -chdir=identity output
agents_client_id`, and its secret with `-raw agents_client_secret`. An agent reaches its sandbox by ssh with the agents'
key (`KEYS_DIR/sandbox_agents`), trusting the host key (`KEYS_DIR/sandbox_host.pub`) under
`*.<name>-eks-sandbox.svc.cluster.local`.

**The bucket, Postgres and the agents' repository** are the foundation's: `terraform -chdir=foundation output`
gives `bucket`, `database_host`, `database_cluster`, `database_secret`, `agents_repository` (`PLATFORM__REGISTRY`: an
agent's image tagged `<agent id>-<version>`) and `expires_days` (`OBJECTS__EXPIRES`: the bucket removes an object
tagged `expires=<days>` after those days; by default 1 and 30, `TF_VAR_expires_days` to change). The models are
Anthropic's, those deploy.env allows (`MODELS_ALLOWED`, `MODEL_DEFAULT`); each agent's key is given it when it's
hosted.

- The agents' namespace, `agents`: Pod Security's restricted level, and a network policy letting in the load
  balancer alone, on 8080 (the load balancer has subnets of its own, with no node or pod in them). An agent hosted
  by [deploy-agents](../deploy-agents/README.md) runs there, as a ServiceAccount of its own with a role of its own
  (Pod Identity): its part of the bucket alone. Its rule on the listener and its target group are its own too.
- The bucket: a pod running as the default namespace's default service account (the platform's own: stock, the
  collector, the checks) reads and writes it by its role, with no key (`s3://<bucket>/<your prefix>`).
- Postgres: one cluster for every agent, each a database and a role of its own, which the agent's deploy makes, as
  with deploy-local's Postgres. From outside the VPC that's done by the Data API as the admin, whose password is in
  `database_secret` and never leaves Secrets Manager:

  ```bash
  aws rds-data execute-statement --resource-arn "$(terraform -chdir=foundation output -raw database_cluster)" \
    --secret-arn "$(terraform -chdir=foundation output -raw database_secret)" --database postgres \
    --sql 'create database shop_myagent'
  ```

  The agent connects from its pod to `database_host` on 5432 as its own role, with `sslmode=require` (TLS is
  required) and a `connect_timeout` above 30 seconds: a paused cluster takes some 15 seconds to wake, longer after a
  day. A framework that holds a connection open keeps it from pausing.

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

`down.sh` refuses while anything but the platform runs in the cluster's default namespace, or anything in the agents'
namespace: take the agents down first. It deletes what runs in the cluster (the sandboxes and their volumes with their
namespace), then destroys the platform's stack. With `--all`, the identity provider (its users with it) and the
foundation: the images with their repositories, the bucket with everything in it, and Postgres with every agent's
database, no snapshot kept. EKS releases its network interfaces some minutes after the cluster is gone; if the
foundation's destroy fails on a subnet still in use, run `bin/down.sh --all` again. The keys in `KEYS_DIR` are left for
you to delete.

## Costs

While the platform is up: the EKS cluster ($0.10 an hour), Auto Mode's nodes (EC2, sized to what's scheduled, plus
Auto Mode's fee on them), the load balancer, and the nodes' public IPv4 addresses. The foundation, which stays when the platform is down, costs the
images' storage in ECR, what's kept in the bucket, and Postgres: nothing but its storage ($0.10 a GB a month) while
paused, $0.12 an ACU-hour while a connection is open (0.5 ACU at least, some $0.06 an hour), and its admin's secret
($0.40 a month). Prices as AWS listed them for us-east-1 on 2026-11-24. Cognito's Essentials plan charges by monthly active user. EFS empty costs nothing. Take the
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

Run again from an empty start the same evening, with the bucket, Postgres and stock answering for itself: up in some
35 minutes, every step passing. `bin/check.sh`: stock refused a call without a token (401) and answered with one;
the bucket written, read and deleted from a pod; Postgres answering by the Data API and reached on 5432 from stock's
pod; a sandbox made, reached and removed. Then `up.sh` again with `platform.env` (some 5 minutes, Terraform changing
nothing): the settings written and checked, and `bin/platform_check_test.sh`'s cases each refused. Then
`down.sh --all`.

Run from deploy-ui on 2026-12-04, with agents: up from an empty start, every step passing (its summary's last lines
broken by an edit of `up.sh` while it ran, so up run again, Terraform changing nothing). Then the agents' namespace,
the load balancer's own subnets and the second test person, sam, added: up again (some 7 minutes, pat kept, sam
made) and the platform's check passing. Both shop agents hosted on it from deploy-agents and checked there
(deploy-agents' README).

## Known gaps

**The way in is HTTP on the load balancer's address.** The contract's `path` way in is HTTPS on the platform's
domain, with its certificate; this one has no domain yet, so `platform.env`'s `INGRESS__HOST` is the load balancer's
own name, over HTTP.

**Agents run on public subnets.** The contract has them in private subnets, which would need a NAT gateway. The
`agents` namespace and its network policy are there; the sandboxes let ssh in from it, and from the default
namespace (the platform's check).

**No agent's database or role is made here.** The platform makes the cluster; an agent's deploy makes its own
database and role in it.

**The platform's pods have the whole bucket.** The default service account's role (stock, the traces collector,
the checks) reads and writes all of it. An agent hosted by deploy-agents has a role of its own, its part alone.

**Test people in the user pool** (with Cognito): `pat` and `sam`, signing in by the tests' client, which is in
`IDENTITY__AUDIENCE` beside the people's. An agent's check calls it as pat, then as sam naming pat's session. Only an
AWS caller allowed `cognito-idp:AdminInitiateAuth` on the pool signs them in; `bin/down.sh --all` removes them with
the pool.

**One Postgres instance, in one zone.** No reader; a day of backups; `down.sh --all` keeps no snapshot.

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
- The bucket and Postgres are Terraform here, in the foundation, where they were made by hand with the AWS CLI; the
  bucket is allowed to the pods' role, where each agent's task role was given it.
- KEDA's and agent-sandbox's manifests are in the folder, checked by hash, instead of fetched from GitHub at deploy.
- Every resource is tagged `deploy-eks=<name>`; the repositories' tags are immutable and scanned on push.
