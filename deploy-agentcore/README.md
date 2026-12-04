# deploy-agentcore

The agent platform on Amazon Bedrock AgentCore, from an empty AWS account. Everything it needs is in this folder:
Terraform for the AWS resources, the stock image's source, and the scripts that run them in order. It needs nothing
else of the project it came from; copy it anywhere.

It makes the platform alone. Agents are deployed into it afterwards, each an AgentCore Runtime of its own.

## What it makes

| Stack | What | Kept by `down.sh` |
|---|---|---|
| `foundation/` | The ECR repository `<name>-stock`. No network: AgentCore Runtime runs the image in its own (public mode) | yes |
| `identity/` | Cognito: a user pool (Essentials), a domain with managed login, the scope `stock/call`, the agents' client (client credentials, token exchange) and the people's client (authorization code). Optional: `IDENTITY=own` takes your OpenID Connect provider | yes |
| `platform/` | `stock`, the stock MCP server as an AgentCore Runtime (MCP protocol, arm64); an AgentCore Gateway in front of it for people's calls, with a policy engine (Cedar, enforced) and two example policies; a credential provider in AgentCore Identity's token vault, holding the agents' client, which exchanges a person's token for stock's (RFC 8693); the runtime's and the gateway's IAM roles | no |

Who calls what:

- **An agent** calls stock directly (`stock_url`), with a token of the agents' client (client credentials, scope
  `stock/call`). AgentCore checks the token; stock checks it again.
- **A person**, or an agent for them, calls the gateway (`gateway_url`) with the person's token (the people's
  client). The policy engine decides each tool call; the gateway exchanges the person's token through the token
  vault and calls stock on their behalf. stock's `caller` tool says whom a call is for and who acts for them.

## What's in the folder

```
deploy.env.example   settings: copy to deploy.env
bin/up.sh            the platform up, start to finish (safe to run again), ending with check.sh
bin/check.sh         stock called as an agent calls it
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

Made as it runs, never in git: `deploy.env` and each stack's `terraform.tfstate`. `identity/terraform.tfstate` holds
the agents' client secret: `up.sh` makes it readable by you alone; keep it as you would that secret. The platform's
state doesn't hold it: it's written to the credential provider as a write-only value (AgentCore Identity keeps it in
Secrets Manager).

## Prerequisites

- An AWS account in a region with AgentCore (Runtime, Gateway, Identity, Policy), and credentials for the AWS CLI v2
  allowed to make Bedrock AgentCore resources, IAM roles, ECR and Cognito.
- Terraform 1.11 or later (write-only values), Docker running with buildx (it builds for arm64), curl, bash.
- Network access to the Terraform registry, ECR, Docker Hub (the image's Python base) and PyPI (the image's
  dependencies, hash-checked).
- No secret to provide with `IDENTITY=cognito`: the scripts make Cognito's. With `IDENTITY=own`: the agents'
  client secret (typed, or `AGENTS_CLIENT_SECRET`), and your provider set up as
  [what you provide](../README.md#what-you-provide) says.

## Deploy

```bash
cp deploy.env.example deploy.env     # then fill it in: NAME, AWS_REGION, IDENTITY ...
bin/up.sh
```

`up.sh` runs five steps, each printed as it starts:

1. **Foundation**: `terraform apply` in `foundation/`.
2. **Identity provider**: `terraform apply` in `identity/` (skipped with `IDENTITY=own`).
3. **Image**: signs Docker in to ECR, builds `images/stock` for linux/arm64 and pushes it as `STOCK_TAG`. A tag
   already in ECR isn't built again.
4. **Platform**: `terraform apply` in `platform/`. Its variables come from the foundation's and identity's outputs;
   the agents' client id and secret are handed to the credential provider as write-only values (with `IDENTITY=own`,
   the secret is asked for, or read from `AGENTS_CLIENT_SECRET` in the shell).
5. **Check**: `bin/check.sh`: a token of the agents' client from the issuer's token endpoint, then stock's tools
   listed and `stock_level` called through AgentCore Runtime. It passes on "S-1: 4 in stock".

It ends with the two addresses. The runtime starts a session's microVM on its first call (some seconds) and stops it
after 60 seconds idle; a session lasts 8 hours at most.

## What the agents get

`terraform -chdir=platform output` gives stock's address (an agent's `STOCK_MCP_URL`), the gateway's, the runtime's
ARN, and the credential provider's name. With Cognito, the agents' client: `terraform -chdir=identity output
agents_client_id`, its secret with `-raw agents_client_secret`, and the token endpoint.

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

With `--all`, the identity provider (its users with it) and the foundation (the image with its repository). With
`IDENTITY=own`, `down.sh` asks for the agents' client secret, as `up.sh` does (or reads `AGENTS_CLIENT_SECRET`): the
credential provider's write-only values are checked on a destroy's plan too, though none is sent.

## Costs

The runtime and the gateway are billed by use: a session's CPU and memory while it runs, each gateway call and policy
decision, each token the vault gets. Nothing runs while nothing calls. The foundation costs the image's storage in
ECR; Cognito's Essentials plan charges by monthly active user; the credential provider's secret is a Secrets Manager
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

## Known gaps

- **No sandbox, Postgres or object storage.** An agent here has stock, the gateway, the token vault and traces alone.
- **The gateway's path isn't checked.** `bin/check.sh` calls stock as an agent does; a person's call through the
  gateway (its policies, the vault's exchange) needs a person signed in to Cognito, which no script makes.

## Differences from the generated deployment

- The stock server runs on an image of its own (Python, `mcp`, PyJWT: `images/stock`), built for arm64 alone, instead
  of the whole agents' base image. Its code is the same; `stock_agentcore.py` imports it as `stock`.
- The Cognito pool is Terraform here, where it was made by hand with the AWS CLI. Its agents' client is made by AWS's
  Cloud Control provider (`awscc`): the AWS provider (6.75) doesn't take `ALLOW_TOKEN_EXCHANGE_DELEGATION`, which
  Cognito's token exchange with an actor needs.
- The gateway's policies are in a file of their own, marked as the example.
- Every resource is tagged `deploy-agentcore=<name>`; the repository's tags are immutable and scanned on push.
