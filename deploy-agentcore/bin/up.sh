#!/usr/bin/env bash
# The AgentCore platform up, from nothing: the foundation, the identity provider, the stock image, the runtime and
# the gateway; then stock called as an agent calls it. Every step can be run again: an up that stopped part way is
# finished by running it again.
#
#   bin/up.sh
#
# Some 5 minutes the first time. See the README.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need aws terraform docker curl
docker buildx version >/dev/null 2>&1 || { echo "Docker's buildx is needed (and Docker running)" >&2; exit 1; }
aws sts get-caller-identity >/dev/null || { echo "The AWS CLI isn't signed in" >&2; exit 1; }
start=$(date +%s)

step "1/5 The foundation: the stock image's repository"
tf foundation init -input=false >/dev/null
tf foundation apply -input=false -auto-approve

step "2/5 The identity provider"
if [ "$IDENTITY" = cognito ]; then
  tf identity init -input=false >/dev/null
  tf identity apply -input=false -auto-approve
  chmod 600 "$ROOT"/identity/terraform.tfstate* # it holds the agents' client secret
else
  echo "Your own: $ISSUER"
fi

step "3/5 The stock image, for arm64 (AgentCore Runtime's)"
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

step "4/5 The runtime, the gateway, the token vault's credential provider, the policies"
platform_vars
tf platform init -input=false >/dev/null
tf platform apply -input=false -auto-approve

step "5/5 stock called as an agent calls it"
"$ROOT/bin/check.sh"

echo
echo "The platform is up ($(( $(date +%s) - start )) s)."
echo "stock (agents):    $(tf platform output -raw stock_url)"
echo "gateway (people):  $(tf platform output -raw gateway_url)"
