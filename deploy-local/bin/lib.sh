# shellcheck shell=bash
# Sourced by the scripts in bin/: deploy.env read, the secrets read where they're made, and the helpers.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ ! -f "$ROOT/deploy.env" ]; then
  echo "No deploy.env: copy deploy.env.example to deploy.env and fill it in." >&2
  exit 1
fi
set -a
# shellcheck source=/dev/null
. "$ROOT/deploy.env"
set +a

: "${NAME:?deploy.env: NAME}" "${IDENTITY_PORT:?deploy.env: IDENTITY_PORT}" "${OBJECTS_PORT:?deploy.env: OBJECTS_PORT}"
: "${CLIENT_URL:?deploy.env: CLIENT_URL}" "${BUCKET:?deploy.env: BUCKET}"
: "${MODELS_ALLOWED:?deploy.env: MODELS_ALLOWED}" "${MODEL_DEFAULT:?deploy.env: MODEL_DEFAULT}"
KEYS_DIR="${KEYS_DIR:-$HOME/.deploy-local/$NAME}"
export KEYS_DIR
SECRETS="$KEYS_DIR/secrets.env"
# The platform's settings for agents, written by bin/up.sh (../CONTRACT.md): NAME=value, the rest of the line the
# value, never sourced.
SETTINGS="$ROOT/platform.env"
# shellcheck disable=SC2034  # used by the scripts that source this
ISSUER="http://identity.localhost:$IDENTITY_PORT/realms/$NAME"

# A setting's value from platform.env, empty when it's not there.
setting() { sed -n "s/^$1=//p" "$SETTINGS" | tail -1; }

# A URL's origin: scheme, host and port.
origin() { printf '%s\n' "$1" | sed -E 's#^([a-z]+://[^/]+).*#\1#'; }

step() { printf '\n== %s\n' "$*"; }

need() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool (see the README's prerequisites)" >&2; exit 1; }
  done
}

# Whether the secrets are made (bin/up.sh's first step).
made() { [ -f "$SECRETS" ]; }

# The secrets, for Compose's file and the scripts: secrets.env, and the sandbox's ssh keys.
secrets() {
  set -a
  # shellcheck source=/dev/null
  . "$SECRETS"
  set +a
  SANDBOX_HOST_KEY="$(cat "$KEYS_DIR/sandbox_host")"
  SANDBOX_AUTHORIZED_KEYS="$(cat "$KEYS_DIR/sandbox_agents.pub")"
  export SANDBOX_HOST_KEY SANDBOX_AUTHORIZED_KEYS
}

compose() {
  docker compose --project-name "$NAME" --project-directory "$ROOT" --file "$ROOT/compose.yaml" "$@"
}
