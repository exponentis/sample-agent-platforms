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
export TF_IN_AUTOMATION=1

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

# The identity provider's values: the issuer, its keys, the two clients.
identity_vars() {
  if [ "$IDENTITY" = cognito ]; then
    tf identity init -input=false >/dev/null
    ISSUER="$(tf identity output -raw issuer)"
    JWKS="$(tf identity output -raw jwks)"
    AGENTS_CLIENT_ID="$(tf identity output -raw agents_client_id)"
    PEOPLE_CLIENT_ID="$(tf identity output -raw people_client_id)"
  fi
}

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
  export TF_VAR_stock_image
  export TF_VAR_issuer="$ISSUER" TF_VAR_jwks="$JWKS"
  export TF_VAR_agents_client_id="$AGENTS_CLIENT_ID" TF_VAR_people_client_id="$PEOPLE_CLIENT_ID"
  TF_VAR_stock_client_id="$AGENTS_CLIENT_ID"
  TF_VAR_stock_client_secret="$(agents_secret)"
  export TF_VAR_stock_client_id TF_VAR_stock_client_secret
}
