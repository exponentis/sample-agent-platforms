# shellcheck shell=bash
# Sourced by the scripts in bin/: deploy.env read, Terraform's variables set from it, and the helpers.
set -euo pipefail
# Everything the scripts write is yours alone: Terraform's state and its backups (the identity stack's hold the
# agents' client secret, the backup a destroy leaves too).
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

: "${NAME:?deploy.env: NAME}" "${AWS_REGION:?deploy.env: AWS_REGION}" "${STOCK_TAG:?deploy.env: STOCK_TAG}"
: "${VPC_CIDR:?deploy.env: VPC_CIDR}" "${ZONE_IDS:?deploy.env: ZONE_IDS}"
: "${MODELS_ALLOWED:?deploy.env: MODELS_ALLOWED}" "${MODEL_DEFAULT:?deploy.env: MODEL_DEFAULT}"
case "${IDENTITY:-}" in
  cognito) : "${CALLBACK_URLS:?deploy.env: CALLBACK_URLS, with IDENTITY=cognito}" ;;
  own) : "${ISSUER:?deploy.env: ISSUER, with IDENTITY=own}" "${JWKS:?deploy.env: JWKS, with IDENTITY=own}" \
         "${AGENTS_CLIENT_ID:?deploy.env: AGENTS_CLIENT_ID, with IDENTITY=own}" \
         "${PEOPLE_CLIENT_ID:?deploy.env: PEOPLE_CLIENT_ID, with IDENTITY=own}" ;;
  *) echo "deploy.env: IDENTITY is cognito or own" >&2; exit 1 ;;
esac

export AWS_REGION
# Terraform reads its variables from TF_VAR_*; a stack ignores those it doesn't declare.
export TF_VAR_name="$NAME" TF_VAR_region="$AWS_REGION" TF_VAR_callback_urls="${CALLBACK_URLS:-[]}"
export TF_VAR_vpc_cidr="$VPC_CIDR" TF_VAR_zone_ids="$ZONE_IDS"
export TF_IN_AUTOMATION=1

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

# The identity provider's values: the issuer, its keys, the two clients; with Cognito the tests' client too (an
# addition: pat's, for the checks).
identity_vars() {
  TESTS_CLIENT_ID=""
  if [ "$IDENTITY" = cognito ]; then
    tf identity init -input=false >/dev/null
    ISSUER="$(tf identity output -raw issuer)"
    JWKS="$(tf identity output -raw jwks)"
    AGENTS_CLIENT_ID="$(tf identity output -raw agents_client_id)"
    PEOPLE_CLIENT_ID="$(tf identity output -raw people_client_id)"
    TESTS_CLIENT_ID="$(tf identity output -raw tests_client_id)"
  fi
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

# The agents' client secret: Cognito's from identity's state; your own provider's asked for, unless it's in the shell.
agents_secret() {
  if [ "$IDENTITY" = cognito ]; then
    tf identity output -raw agents_client_secret
  elif [ -n "${AGENTS_CLIENT_SECRET:-}" ]; then
    printf '%s' "$AGENTS_CLIENT_SECRET"
  else
    local secret
    read -rsp "The agents' client secret: " secret </dev/tty
    echo >/dev/tty
    printf '%s' "$secret"
  fi
}

# The platform's variables, the agents' client among them for the credential provider. A destroy needs them too:
# the provider checks the write-only values' length on every plan, though a destroy sends none of them.
platform_vars() {
  tf foundation init -input=false >/dev/null
  identity_vars
  TF_VAR_stock_image="$(tf foundation output -raw stock_repository):$STOCK_TAG"
  # A foundation made before it had a network has no such outputs: a down still goes through, the next up makes it.
  TF_VAR_public_subnet_id="$(tf foundation output -raw public_subnet_id 2>/dev/null || echo none)"
  TF_VAR_private_route_table_id="$(tf foundation output -raw private_route_table_id 2>/dev/null || echo none)"
  export TF_VAR_stock_image TF_VAR_public_subnet_id TF_VAR_private_route_table_id
  export TF_VAR_issuer="$ISSUER" TF_VAR_jwks="$JWKS"
  export TF_VAR_agents_client_id="$AGENTS_CLIENT_ID" TF_VAR_people_client_id="$PEOPLE_CLIENT_ID"
  TF_VAR_stock_client_id="$AGENTS_CLIENT_ID"
  TF_VAR_stock_client_secret="$(agents_secret)"
  export TF_VAR_stock_client_id TF_VAR_stock_client_secret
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
