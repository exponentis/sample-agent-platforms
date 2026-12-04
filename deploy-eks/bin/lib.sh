# shellcheck shell=bash
# Sourced by the scripts in bin/: deploy.env read, Terraform's variables set from it, and the helpers.
set -euo pipefail
# Everything the scripts write is yours alone: Terraform's state and its backups (the identity stack's hold the
# agents' client secret, the backup a destroy leaves too), the rendered files, the kubeconfig.
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ ! -f "$ROOT/deploy.env" ]; then
  echo "No deploy.env: copy deploy.env.example to deploy.env and fill it in." >&2
  exit 1
fi
set -a
# shellcheck source=/dev/null
. "$ROOT/deploy.env"
set +a

: "${NAME:?deploy.env: NAME}" "${AWS_REGION:?deploy.env: AWS_REGION}" "${VPC_CIDR:?deploy.env: VPC_CIDR}"
: "${ZONE_IDS:?deploy.env: ZONE_IDS}" "${STOCK_TAG:?deploy.env: STOCK_TAG}" "${SANDBOX_TAG:?deploy.env: SANDBOX_TAG}"
: "${MODELS_ALLOWED:?deploy.env: MODELS_ALLOWED}" "${MODEL_DEFAULT:?deploy.env: MODEL_DEFAULT}"
case "${IDENTITY:-}" in
  cognito) : "${CALLBACK_URLS:?deploy.env: CALLBACK_URLS, with IDENTITY=cognito}" ;;
  own) : "${ISSUER:?deploy.env: ISSUER, with IDENTITY=own}" "${JWKS:?deploy.env: JWKS, with IDENTITY=own}" \
         "${AUDIENCE:?deploy.env: AUDIENCE, with IDENTITY=own}" \
         "${PEOPLE_CLIENT_ID:?deploy.env: PEOPLE_CLIENT_ID, with IDENTITY=own}" ;;
  *) echo "deploy.env: IDENTITY is cognito or own" >&2; exit 1 ;;
esac

export AWS_REGION
# Terraform reads its variables from TF_VAR_*; a stack ignores those it doesn't declare.
export TF_VAR_name="$NAME" TF_VAR_region="$AWS_REGION" TF_VAR_vpc_cidr="$VPC_CIDR" TF_VAR_zone_ids="$ZONE_IDS"
export TF_VAR_callback_urls="${CALLBACK_URLS:-[]}"
export TF_IN_AUTOMATION=1

PREFIX="$NAME-eks"
OUT="$ROOT/out"
export KUBECONFIG="$OUT/kubeconfig"
# shellcheck disable=SC2034  # used by the scripts that source this
KEYS="${KEYS_DIR:-$HOME/.deploy-eks/$NAME}"

# The platform's settings for agents, written by bin/up.sh (../CONTRACT.md): NAME=value, the rest of the line the
# value, never sourced.
SETTINGS="$ROOT/platform.env"
setting() { sed -n "s/^$1=//p" "$SETTINGS" | tail -1; }

# The origins of a JSON list of URLs (CALLBACK_URLS), comma-separated: scheme, host and port each.
origins() { grep -oE '[a-z]+://[^/"]+' <<<"$1" | sort -u | paste -sd, -; }

step() { printf '\n== %s\n' "$*"; }

need() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool (see the README's prerequisites)" >&2; exit 1; }
  done
}

tf() {
  local stack=$1
  shift
  terraform -chdir="$ROOT/$stack" "$@"
}

# Whether a stack has anything in its state.
made() {
  [ -f "$ROOT/$1/terraform.tfstate" ] || return 1
  tf "$1" init -input=false >/dev/null
  [ -n "$(tf "$1" state list)" ]
}

# The platform's variables: the foundation's outputs, the images, and the identity provider's.
platform_vars() {
  tf foundation init -input=false >/dev/null
  [ "$IDENTITY" = own ] || tf identity init -input=false >/dev/null
  TF_VAR_subnet_ids="$(tf foundation output -json subnet_ids)"
  TF_VAR_postgres_group_id="$(tf foundation output -raw postgres_group_id)"
  TF_VAR_front_subnet_ids="$(tf foundation output -json front_subnet_ids)"
  TF_VAR_front_cidrs="$(tf foundation output -json front_cidrs)"
  # A foundation made before it had a bucket has no such output: a down still goes through, the next up makes it.
  TF_VAR_bucket="$(tf foundation output -raw bucket 2>/dev/null || echo none)"
  TF_VAR_stock_image="$(tf foundation output -raw stock_repository):$STOCK_TAG"
  TF_VAR_sandbox_image="$(tf foundation output -raw sandbox_repository):$SANDBOX_TAG"
  if [ "$IDENTITY" = cognito ]; then
    TF_VAR_issuer="$(tf identity output -raw issuer)"
    TF_VAR_jwks="$(tf identity output -raw jwks)"
    TF_VAR_audience="$(tf identity output -raw audience)"
  else
    TF_VAR_issuer="$ISSUER" TF_VAR_jwks="$JWKS" TF_VAR_audience="$AUDIENCE"
  fi
  export TF_VAR_subnet_ids TF_VAR_front_subnet_ids TF_VAR_front_cidrs TF_VAR_postgres_group_id TF_VAR_bucket TF_VAR_stock_image TF_VAR_sandbox_image
  export TF_VAR_issuer TF_VAR_jwks TF_VAR_audience
}

# kubectl's configuration for the cluster, written into out/ (0600). False where there's no cluster.
kubeconfig() {
  aws eks describe-cluster --name "$PREFIX" --query cluster.status --output text >/dev/null 2>&1 || return 1
  mkdir -p "$OUT"
  aws eks update-kubeconfig --name "$PREFIX" --kubeconfig "$KUBECONFIG" >/dev/null
  chmod 600 "$KUBECONFIG"
}

# The settings' registry and expiry rules against what's in the account: the repository there; for each of
# OBJECTS__EXPIRES's days, a rule of the sessions' bucket removing what's tagged expires=<days> after those days.
registry_and_expiry() {
  local registry expires bucket rules days
  registry="$(setting PLATFORM__REGISTRY)"
  [ "$(aws ecr describe-repositories --repository-names "${registry#*/}" --output text \
      --query 'repositories[0].repositoryUri' 2>/dev/null)" = "$registry" ] \
    || { echo "PLATFORM__REGISTRY: no repository $registry" >&2; return 1; }
  echo "PLATFORM__REGISTRY: the repository there"
  expires="$(setting OBJECTS__EXPIRES)"
  bucket="$(setting STORES__SESSIONS__S3)"
  bucket="${bucket#s3://}"
  # shellcheck disable=SC2016  # the backquotes are JMESPath's
  rules="$(aws s3api get-bucket-lifecycle-configuration --bucket "$bucket" --output text \
    --query 'Rules[?Status==`Enabled`].[Filter.Tag.Key,Filter.Tag.Value,Expiration.Days]' 2>/dev/null || true)"
  for days in ${expires//,/ }; do
    awk -v d="$days" '$1 == "expires" && $2 == d && $3 == d { found = 1 } END { exit !found }' <<<"$rules" \
      || { echo "OBJECTS__EXPIRES: $bucket has no rule removing what's tagged expires=$days after $days days" >&2
           return 1; }
  done
  echo "OBJECTS__EXPIRES: $bucket removes what's tagged expires=<days> after those days, for $expires"
}

# A test person's access token (its name, $1; pat by default), by the tests' client: Cognito's admin sign-in, as this
# machine's AWS caller, the password from identity's state, on no command line and never printed. The request goes to
# the AWS CLI in a file of its own (this CLI takes no --cli-input-json from a pipe), in a directory yours alone, removed
# on leaving, a failure too. With IDENTITY=own: none, nothing printed.
person_token() (
  [ "$IDENTITY" = cognito ] || exit 0
  name="${1:-pat}"
  tf identity init -input=false >/dev/null
  pool="$(tf identity output -raw user_pool_id)"
  client="$(tf identity output -raw tests_client_id)"
  dir="$(mktemp -d)"
  trap 'rm -rf "${dir:?}"' EXIT
  tf identity output -json tests_passwords | python3 -I -c '
import json, sys
password = json.load(sys.stdin)[sys.argv[3]]
print(json.dumps({"UserPoolId": sys.argv[1], "ClientId": sys.argv[2], "AuthFlow": "ADMIN_USER_PASSWORD_AUTH",
                  "AuthParameters": {"USERNAME": sys.argv[3], "PASSWORD": password}}))' "$pool" "$client" "$name" \
    > "$dir/sign-in.json"
  aws cognito-idp admin-initiate-auth --cli-input-json "file://$dir/sign-in.json" \
    --query AuthenticationResult.AccessToken --output text
)
