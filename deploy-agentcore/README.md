# deploy-agentcore

The agent platform on Amazon Bedrock AgentCore, from an empty AWS account. Everything it needs is in this folder:
Terraform for the AWS resources, the stock image's source, and the scripts that run them in order. It needs nothing
else of the project it came from; copy it anywhere.

It makes the platform alone. Agents are deployed into it afterwards, each an AgentCore Runtime of its own. What it
offers them is written into `platform.env`, the platform's side of [the contract](../CONTRACT.md), and checked at
each up.

## What it makes

| Stack | What | Kept by `down.sh` |
|---|---|---|
| `foundation/` | The ECR repository `<name>-stock`; the S3 bucket `<name>-agents-<account>` (nothing public); Postgres and its network: a VPC with one public and two private subnets, S3's gateway endpoint, the Aurora PostgreSQL Serverless v2 cluster `<name>-postgres` (17, 0 to 2 ACU, paused after 5 minutes unused, its admin's password in Secrets Manager, the Data API on) behind the security group `<name>-postgres`, and the group `<name>-agentcore` for the agents' runtimes that reach it. stock stays in AgentCore's own network (public mode) | yes |
| `identity/` | Cognito: a user pool (Essentials), a domain with managed login, the scope `stock/call`, the agents' client (client credentials, token exchange) and the people's client (authorization code); an addition for the checks: two test people, `pat` and `sam`, and the tests' client signing them in by AWS's admin call alone (`ADMIN_USER_PASSWORD_AUTH`, no password to a public endpoint), their passwords made here and kept in the stack's state. Optional: `IDENTITY=own` takes your OpenID Connect provider, with no test person | yes |
| `platform/` | `stock`, the stock MCP server as an AgentCore Runtime (MCP protocol, arm64); an AgentCore Gateway in front of it for people's calls, with a policy engine (Cedar, enforced) and two example policies; a credential provider in AgentCore Identity's token vault, holding the agents' client, which exchanges a person's token for stock's (RFC 8693); the runtime's and the gateway's IAM roles; a NAT gateway and the private subnets' route to it, the way out of a runtime in the VPC | no |

Who calls what:

- **An agent** calls stock directly (`stock_url`), with a token of the agents' client (client credentials, scope
  `stock/call`). AgentCore checks the token; stock checks it again.
- **A person**, or an agent for them, calls the gateway (`gateway_url`) with the person's token (the people's
  client). The policy engine decides each tool call; the gateway exchanges the person's token through the token
  vault and calls stock on their behalf. stock's `caller` tool says whom a call is for and who acts for them.

## What's in the folder

```
deploy.env.example   settings: copy to deploy.env
platform.env         what the platform offers agents, the contract's names; written by up.sh (not in git)
bin/up.sh            the platform up, start to finish (safe to run again), ending with check.sh
bin/check.sh         platform.env checked; stock called as an agent calls it; the bucket and Postgres asked
bin/platform_check.py  platform.env read as the contract reads it, then against what's there (a local container)
bin/platform_check_test.sh  platform_check.py given a wrong case for each thing only this place shows, each refused
bin/down.sh          the platform down; --all for the foundation and identity provider too
bin/removes.sh       what down.sh (or down.sh --all) would take away, one line each
bin/status.sh        what's up
bin/lib.sh           shared by the scripts
foundation/          Terraform
identity/            Terraform (Cognito)
platform/            Terraform: main.tf, and policies.tf (the gateway's policies: an example, to change)
images/stock/        the stock MCP server: stock.py, stock_agentcore.py (AgentCore's contract), its token check,
                     Dockerfile, locked requirements, lock.sh
```

Made as it runs, never in git: `deploy.env`, `platform.env` and each stack's `terraform.tfstate`.
`identity/terraform.tfstate` holds the agents' client secret: `up.sh` makes it readable by you alone; keep it as you
would that secret. The platform's state doesn't hold it: it's written to the credential provider as a write-only value
(AgentCore Identity keeps it in Secrets Manager).

## Prerequisites

- An AWS account in a region with AgentCore (Runtime, Gateway, Identity, Policy), and credentials for the AWS CLI v2
  allowed to make Bedrock AgentCore resources, IAM roles, ECR, Cognito, S3, EC2 (VPC, security groups, a NAT
  gateway) and RDS (Aurora), and to call the RDS Data API with the admin's secret (`rds-data:ExecuteStatement`,
  `secretsmanager:GetSecretValue`: `check.sh`); for the settings, to read Transaction Search's state
  (`xray:GetTraceSegmentDestination`), a user pool's client (`cognito-idp:DescribeUserPoolClient`), the bucket's
  existence and expiry rules (`s3:ListBucket`, `s3:GetLifecycleConfiguration`), the agents' repository
  (`ecr:DescribeRepositories`) and the Postgres cluster's endpoint (`rds:DescribeDBClusters`).
- Terraform 1.11 or later (write-only values), Docker running with buildx (it builds for arm64), the AWS CLI v2,
  curl, bash.
- Network access to the Terraform registry, ECR, Docker Hub (the image's Python base) and PyPI (the image's
  dependencies, hash-checked).
- No secret to provide with `IDENTITY=cognito`: the scripts make Cognito's. With `IDENTITY=own`: the agents'
  client secret (typed, or `AGENTS_CLIENT_SECRET`), and your provider set up as
  [what you provide](../README.md#what-you-provide) says.

## Deploy

```bash
cp deploy.env.example deploy.env     # then fill it in: NAME, AWS_REGION, ZONE_IDS, IDENTITY ...
bin/up.sh
```

`up.sh` runs six steps, each printed as it starts:

1. **Foundation**: `terraform apply` in `foundation/`. Some 8 minutes the first time, Postgres most of it.
2. **Identity provider**: `terraform apply` in `identity/` (skipped with `IDENTITY=own`).
3. **Image**: signs Docker in to ECR, builds `images/stock` for linux/arm64 and pushes it as `STOCK_TAG`. A tag
   already in ECR isn't built again.
4. **Platform**: `terraform apply` in `platform/`. Its variables come from the foundation's and identity's outputs;
   the agents' client id and secret are handed to the credential provider as write-only values (with `IDENTITY=own`,
   the secret is asked for, or read from `AGENTS_CLIENT_SECRET` in the shell).
5. **The settings**, `platform.env`, written from what's made: the platform's side of [the contract](../CONTRACT.md)
   (way in `runtime`, a refusal answered 200, the people's client as the audience, S3 by `role`; telemetry
   `runtime` only where the account's Transaction Search is on), and the additions (stock's runtime with the token
   vault's credential provider, the gateway). No secret in it.
6. **Check**: `bin/check.sh`. The settings first: no secret's value in them; with Cognito, the audience's clients (the
   people's and the tests') the user pool's, and pat signing in by the tests' client; read as the contract reads them
   and checked against what's there (`bin/platform_check.py`, in a local build of stock's image: these addresses are
   public): the issuer's discovery document names the same issuer and keys, the bucket refuses an anonymous call,
   stock's runtime and the gateway refuse a call without a token; the bucket there; Transaction Search on where the
   settings say `runtime`; pat's token checked as an agent checks it (issuer, keys, audience, `sub`; with your own
   provider, no person is scripted, and it isn't). Then a token of the agents' client from the issuer's token
   endpoint, then stock's tools listed and `stock_level` called through AgentCore Runtime ("S-1: 4 in stock"). Then,
   from this machine, the bucket's public access found blocked, and Postgres answering `select 1` as its admin by the
   Data API (a paused one is woken, 3 minutes waited at most).

It ends with the two addresses. The runtime starts a session's microVM on its first call (some seconds) and stops it
after 60 seconds idle; a session lasts 8 hours at most.

## What the agents get

`platform.env` says it in the contract's names, as an agent's deploy reads it ([what each place
offers](../CONTRACT.md#what-each-place-offers)). In detail, `terraform -chdir=platform output` gives stock's address (an
agent's `STOCK_MCP_URL`), the gateway's, the runtime's ARN, and the credential provider's name. With Cognito, the
agents' client: `terraform -chdir=identity output agents_client_id`, its secret with `-raw agents_client_secret`, and
the token endpoint.

**The bucket, Postgres and the agents' repository** are the foundation's: `terraform -chdir=foundation output`
gives `bucket`, `database_host`, `database_cluster`, `database_secret`, `private_subnet_ids` and `runtimes_group_id`
(`PLATFORM__SUBNETS`, `PLATFORM__SECURITY_GROUP`: where a runtime reaching Postgres is placed), `agents_repository`
(`PLATFORM__REGISTRY`: an agent's image tagged `<agent id>-<version>`) and `expires_days` (`OBJECTS__EXPIRES`: the
bucket removes an object tagged `expires=<days>` after those days; by default 1 and 30, `TF_VAR_expires_days` to
change). The models are Anthropic's, those deploy.env allows (`MODELS_ALLOWED`, `MODEL_DEFAULT`); each agent's key is
given it when it's hosted.

- The bucket: an agent's runtime reaches it by its own IAM role, which the agent's deploy makes and allows in it
  (`s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` on `arn:aws:s3:::<bucket>/<its prefix>/*`). In public mode or
  in the VPC, where S3's gateway endpoint carries the calls.
- Postgres: one cluster for every agent, each a database and a role of its own, which the agent's deploy makes by
  the Data API as the admin, whose password is in `database_secret` and never leaves Secrets Manager:

  ```bash
  aws rds-data execute-statement --resource-arn "$(terraform -chdir=foundation output -raw database_cluster)" \
    --secret-arn "$(terraform -chdir=foundation output -raw database_secret)" --database postgres \
    --sql 'create database shop_myagent'
  ```

  Only a runtime in the VPC reaches it: made with `network_mode = "VPC"`, the subnets `private_subnet_ids` and the
  security group `runtimes_group_id`. It connects to `database_host` on 5432 as its own role, with
  `sslmode=require` (TLS is required) and a `connect_timeout` above 30 seconds: a paused cluster takes some 15
  seconds to wake, longer after a day. Its way to the internet (the model's API, the identity provider, AWS's
  services) is the platform's NAT gateway: none while the platform is down. Agents that keep nothing in Postgres
  stay in public mode.

A person to sign in with, in Cognito (the password typed, not on the command line; changed at first sign-in):

```bash
POOL=$(terraform -chdir=identity output -raw user_pool_id)
read -rs "TEMP?Temporary password: "; echo     # bash: read -rsp "Temporary password: " TEMP; echo
aws cognito-idp admin-create-user --user-pool-id $POOL --username tester --message-action SUPPRESS \
  --temporary-password "$TEMP" > /dev/null; unset TEMP
```

## Traces

AgentCore Observability keeps runtimes' spans only with CloudWatch's Transaction Search on. It's a setting of the
whole account in a region, not of this platform, so no script turns it on or off. Once, if it isn't on yet (the
account id in place of `<account>`):

```bash
aws logs put-resource-policy --policy-name TransactionSearchXRayAccess --policy-document '{"Version": "2012-10-17",
  "Statement": [{"Sid": "TransactionSearchXRayAccess", "Effect": "Allow", "Principal": {"Service": "xray.amazonaws.com"},
  "Action": "logs:PutLogEvents", "Resource": ["arn:aws:logs:<region>:<account>:log-group:aws/spans:*",
  "arn:aws:logs:<region>:<account>:log-group:/aws/application-signals/data:*"],
  "Condition": {"ArnLike": {"aws:SourceArn": "arn:aws:xray:<region>:<account>:*"},
  "StringEquals": {"aws:SourceAccount": "<account>"}}}]}'
aws xray update-trace-segment-destination --destination CloudWatchLogs
```

## Status and teardown

```bash
bin/status.sh
bin/removes.sh       # what bin/down.sh would take away (--all: what bin/down.sh --all would)
bin/down.sh          # the platform; the foundation, identity provider and image stay
bin/down.sh --all    # everything
```

`down.sh` takes the NAT gateway away with the platform: a runtime in the VPC has no way out till the next `up.sh`.
With `--all`, the identity provider (its users with it) and the foundation: the image with its repository, the
bucket with everything in it, the network, and Postgres with every agent's database, no snapshot kept. Take the
agents down first: a runtime in the VPC keeps network interfaces in the private subnets, and the foundation's
destroy fails on a subnet or a group still in use. With
`IDENTITY=own`, `down.sh` asks for the agents' client secret, as `up.sh` does (or reads `AGENTS_CLIENT_SECRET`): the
credential provider's write-only values are checked on a destroy's plan too, though none is sent.

## Costs

The runtime and the gateway are billed by use: a session's CPU and memory while it runs, each gateway call and policy
decision, each token the vault gets. The NAT gateway isn't by use: $0.045 an hour (some $33 a month) and $0.045 a GB through it, its address $0.005 an
hour, for as long as the platform is up. Take the platform down when no agent in the VPC is used. The foundation
costs what's kept in the bucket; Postgres, nothing but its storage ($0.10 a GB a month) while paused, $0.12 an
ACU-hour while a connection is open (0.5 ACU at least, some $0.06 an hour), and its admin's secret ($0.40 a month);
the VPC and S3's endpoint, nothing. Prices as AWS listed them for us-east-1 on 2026-11-24. It also costs the
image's storage in ECR; Cognito's Essentials plan charges by monthly active user; the credential provider's secret is a Secrets Manager
secret.

## Changing it

- **The gateway's policies**: `platform/policies.tf`. A tool is `<target>___<tool>` (`stock___stock_level`).
- **The image**: change it, give it a new tag in `deploy.env`, run `bin/up.sh`.
- **Its dependencies**: change `images/stock/requirements.in`, run `images/stock/lock.sh` (uv, in Docker), then a
  new tag.
- **The agents' client secret** (rotated at the provider): raise `client_credentials_version` in `platform/main.tf`
  by one, run `bin/up.sh`.
- **Terraform's providers**: each stack's `.terraform.lock.hcl` pins them; `terraform providers lock` to change.

## Run on AWS

Run from an empty start on 2026-12-03 (us-east-1), from deploy-ui: up in some 7 minutes, every step passing, then
`bin/check.sh` passing. Seen there: the agents' Cognito client made by the Cloud Control provider (below) and its
token taken; stock's tools listed and `stock_level` called through AgentCore Runtime. The first `bin/down.sh --all`
was refused, nothing destroyed: the credential provider's write-only values are checked on a destroy's plan too, and
it was given none; since then every plan is given them, and the second took everything away.

The bucket, Postgres, their network and the NAT gateway were added after that run (2026-12-03) and haven't been
run on AWS: `terraform validate` passes on both stacks, and the scripts parse. The same Aurora cluster, NAT gateway
and endpoint, made by the AWS CLI, ran in the project this came from (2026-11-25).

## Known gaps

- **The bucket, Postgres and the NAT gateway aren't run on AWS yet** (above): the foundation's and the platform's
  applies, `check.sh`'s two new checks and the teardown are untried.
- **Postgres isn't checked from a runtime.** `check.sh` asks it by the Data API from this machine; 5432 from a
  runtime in the VPC, and that runtime's way out through the NAT gateway, need an agent deployed there.
- **No agent's database, role or bucket policy is made here.** The platform makes the cluster and the bucket; an
  agent's deploy makes its own database and role, and allows its own role in the bucket.
- **One NAT gateway, in one zone** (the first of `ZONE_IDS`). If that zone fails, the runtimes in both private
  subnets lose their way out. No interface endpoints: a runtime's calls to AWS's services other than S3 go through
  the NAT gateway to their public endpoints, over TLS.
- **One Postgres instance, in one zone.** No reader; a day of backups; `down.sh --all` keeps no snapshot.
- **No sandbox.**
- **The gateway's path isn't checked.** `bin/check.sh` calls stock as an agent does; a person's call through the
  gateway (its policies, the vault's exchange) needs a person's token of the people's client, the gateway's one
  allowed client. pat's tokens are the tests' client's, allowed by the agents (`IDENTITY__AUDIENCE`) alone.
- **Test people in the user pool** (with Cognito): `pat` and `sam`, signing in by the tests' client, which is in
  `IDENTITY__AUDIENCE` beside the people's. An agent's check calls it as pat, then as sam naming pat's session. Only
  an AWS caller allowed `cognito-idp:AdminInitiateAuth` on the pool signs them in; `bin/down.sh --all` removes them
  with the pool.

## Differences from the generated deployment

- The stock server runs on an image of its own (Python, `mcp`, PyJWT: `images/stock`), built for arm64 alone, instead
  of the whole agents' base image. Its code is the same; `stock_agentcore.py` imports it as `stock`.
- The Cognito pool is Terraform here, where it was made by hand with the AWS CLI. Its agents' client is made by AWS's
  Cloud Control provider (`awscc`): the AWS provider (6.75) doesn't take `ALLOW_TOKEN_EXCHANGE_DELEGATION`, which
  Cognito's token exchange with an actor needs.
- The gateway's policies are in a file of their own, marked as the example.
- The bucket, Postgres, their network and the NAT gateway are Terraform here, where they were made by hand with the
  AWS CLI, in a VPC of this folder's own instead of the one shared with ECS and EKS. The NAT gateway is the
  platform's, up and down with it, where it was a stack of its own.
- Every resource is tagged `deploy-agentcore=<name>`; the repository's tags are immutable and scanned on push.
