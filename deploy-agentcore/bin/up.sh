#!/usr/bin/env bash
# The AgentCore platform up, from nothing: the foundation (the bucket, Postgres and its network among it), the
# identity provider, the stock image, the runtime, the gateway and the NAT gateway; then its settings for agents
# written (platform.env, the contract's platform side) and checked against what's there, stock called as an agent
# calls it, and the bucket and Postgres asked. Every step can be run again: an up that stopped part way is
# finished by running it again.
#
#   bin/up.sh
#
# Some 15 minutes the first time (Postgres some 8). See the README.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need aws terraform docker curl
docker buildx version >/dev/null 2>&1 || { echo "Docker's buildx is needed (and Docker running)" >&2; exit 1; }
aws sts get-caller-identity >/dev/null || { echo "The AWS CLI isn't signed in" >&2; exit 1; }
start=$(date +%s)

step "1/6 The foundation: the repository, the bucket, the network, Postgres (some 8 minutes the first time)"
tf foundation init -input=false >/dev/null
tf foundation apply -input=false -auto-approve

step "2/6 The identity provider"
if [ "$IDENTITY" = cognito ]; then
  tf identity init -input=false >/dev/null
  tf identity apply -input=false -auto-approve
  chmod 600 "$ROOT"/identity/terraform.tfstate* # it holds the agents' client secret
else
  echo "Your own: $ISSUER"
fi

step "3/6 The stock image, for arm64 (AgentCore Runtime's)"
repository="$(tf foundation output -raw stock_repository)"
aws ecr get-login-password | docker login --username AWS --password-stdin "${repository%%/*}" >/dev/null
docker buildx inspect deploy-agentcore >/dev/null 2>&1 \
  || docker buildx create --name deploy-agentcore --driver docker-container >/dev/null
if aws ecr describe-images --repository-name "$NAME-stock" --image-ids imageTag="$STOCK_TAG" >/dev/null 2>&1; then
  echo "$NAME-stock:$STOCK_TAG is pushed already"
else
  docker buildx build --builder deploy-agentcore --platform linux/arm64 -t "$repository:$STOCK_TAG" --push \
    "$ROOT/images/stock"
fi

step "4/6 The runtime, the gateway, the token vault's credential provider, the policies, the NAT gateway"
platform_vars
tf platform init -input=false >/dev/null
tf platform apply -input=false -auto-approve

step "5/6 The platform's settings, $SETTINGS"
# What the platform offers agents, in the contract's names (../CONTRACT.md), from what's made. No secret in it. A
# slot this platform doesn't fill has no setting, so an agent needing it is refused by the contract. Telemetry is
# AgentCore's own (runtime) where the account sends traces to CloudWatch (Transaction Search, a one-time step).
tf foundation init -input=false >/dev/null
search="$(aws xray get-trace-segment-destination --output text --query '[Destination,Status]' 2>/dev/null || true)"
{
  echo "# deploy-agentcore's platform settings, written by bin/up.sh: the contract's platform side (../CONTRACT.md)."
  echo "PLATFORM__NAME=$NAME"
  echo "PLATFORM__REGISTRY=$(tf foundation output -raw agents_repository)"
  echo "PLATFORM__SUBNETS=$(tf foundation output -json private_subnet_ids | tr -d '[]" \n')"
  echo "PLATFORM__SECURITY_GROUP=$(tf foundation output -raw runtimes_group_id)"
  echo
  echo "IDENTITY__ISSUER=$ISSUER"
  echo "IDENTITY__JWKS=$JWKS"
  echo "IDENTITY__AUDIENCE=$PEOPLE_CLIENT_ID${TESTS_CLIENT_ID:+,$TESTS_CLIENT_ID}"
  echo "IDENTITY__USER_CLAIM=sub"
  echo
  echo "INGRESS__KIND=runtime"
  [ -z "$(origins "${CALLBACK_URLS:-}")" ] || echo "INGRESS__ORIGINS=$(origins "$CALLBACK_URLS")"
  echo "INGRESS__REFUSAL_STATUS=200"
  echo "AGENTS__PORT=8080"
  echo
  echo "OBJECTS__REGION=$AWS_REGION"
  echo "OBJECTS__CREDENTIALS=role"
  echo "OBJECTS__EXPIRES=$(tf foundation output -json expires_days | tr -d '[] \n')"
  echo "STORES__SESSIONS__S3=s3://$(tf foundation output -raw bucket)"
  echo "STORES__WORKSPACES__S3=s3://$(tf foundation output -raw bucket)"
  [ "$(tr -s '[:space:]' ' ' <<<"$search")" != "CloudWatchLogs ACTIVE " ] || echo "TELEMETRY__ENDPOINT=runtime"
  echo
  echo "MODELS__ANTHROPIC__PROVIDER=anthropic"
  echo "MODELS__ANTHROPIC__CREDENTIALS=keys"
  echo "MODELS__ANTHROPIC__ALLOWED=$MODELS_ALLOWED"
  echo "MODELS__DEFAULT__ACCESS=anthropic"
  echo "MODELS__DEFAULT__ID=$MODEL_DEFAULT"
  echo
  echo "DATABASE__ENDPOINT=postgresql://$(tf foundation output -raw database_host):5432?sslmode=require"
  echo "DATABASE__CREDENTIALS=keys"
  echo
  echo "# Additions, beyond the contract (../CONTRACT.md, Additions): no need of an agent's is matched to them yet."
  echo "# stock's token is had from the token vault, by its credential provider, as an agent's runtime has one."
  echo "TOOLS__STOCK__URL=$(tf platform output -raw stock_url)"
  echo "TOOLS__STOCK__SCOPE=stock/call"
  echo "TOOLS__STOCK__CLIENT=$AGENTS_CLIENT_ID"
  echo "TOOLS__STOCK__PROVIDER=$(tf platform output -raw credential_provider)"
  echo "GATEWAY__URL=$(tf platform output -raw gateway_url)"
} > "$SETTINGS.new"
mv "$SETTINGS.new" "$SETTINGS"
echo "written"

step "6/6 Checked: the settings against what's there, stock called as an agent calls it, the bucket, Postgres"
"$ROOT/bin/check.sh"

echo
echo "The platform is up ($(( $(date +%s) - start )) s)."
echo "Settings:          $SETTINGS"
echo "stock (agents):    $(tf platform output -raw stock_url)"
echo "gateway (people):  $(tf platform output -raw gateway_url)"
echo "bucket:            s3://$(tf foundation output -raw bucket)"
echo "Postgres:          $(tf foundation output -raw database_host):5432 (from a runtime in the VPC)"
