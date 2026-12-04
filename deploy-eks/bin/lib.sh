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
case "${IDENTITY:-}" in
  cognito) : "${CALLBACK_URLS:?deploy.env: CALLBACK_URLS, with IDENTITY=cognito}" ;;
  own) : "${ISSUER:?deploy.env: ISSUER, with IDENTITY=own}" "${JWKS:?deploy.env: JWKS, with IDENTITY=own}" \
         "${AUDIENCE:?deploy.env: AUDIENCE, with IDENTITY=own}" ;;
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
  TF_VAR_stock_image="$(tf foundation output -raw stock_repository):$STOCK_TAG"
  TF_VAR_sandbox_image="$(tf foundation output -raw sandbox_repository):$SANDBOX_TAG"
  if [ "$IDENTITY" = cognito ]; then
    TF_VAR_issuer="$(tf identity output -raw issuer)"
    TF_VAR_jwks="$(tf identity output -raw jwks)"
    TF_VAR_audience="$(tf identity output -raw audience)"
  else
    TF_VAR_issuer="$ISSUER" TF_VAR_jwks="$JWKS" TF_VAR_audience="$AUDIENCE"
  fi
  export TF_VAR_subnet_ids TF_VAR_postgres_group_id TF_VAR_stock_image TF_VAR_sandbox_image
  export TF_VAR_issuer TF_VAR_jwks TF_VAR_audience
}

# kubectl's configuration for the cluster, written into out/ (0600). False where there's no cluster.
kubeconfig() {
  aws eks describe-cluster --name "$PREFIX" --query cluster.status --output text >/dev/null 2>&1 || return 1
  mkdir -p "$OUT"
  aws eks update-kubeconfig --name "$PREFIX" --kubeconfig "$KUBECONFIG" >/dev/null
  chmod 600 "$KUBECONFIG"
}
