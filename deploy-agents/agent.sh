# shellcheck shell=bash
# An agent's deploy folder's steps (deploy-agents/deploy-<agent>-<platform>/bin/*.sh source this, the step its first
# argument): its deploy.env read; for up and check, the agent wired to its platform as the platform's settings say now
# (deploy_agent.py wire: the contract, each need unmet said); then the step of its place (places/<place>.sh) on the
# wiring in its out/. status, removes and down read the last wiring written, so they work with the platform gone
# (none written yet: wired first, where the platform is there).
set -euo pipefail
umask 077  # what the steps write (its Terraform state among it) is yours alone

STEP="${1:?a step}"
shift
DEPLOY_AGENTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FOLDER="$(cd "$(dirname "$0")/.." && pwd)"
HERE="$FOLDER/out"  # its wiring and its place's state

if [ ! -f "$FOLDER/deploy.env" ]; then
  echo "No deploy.env: copy deploy.env.example to deploy.env." >&2
  exit 1
fi

case "$STEP" in
  up | check)
    command -v python3 >/dev/null || { echo "python3 is needed" >&2; exit 1; }
    python3 "$DEPLOY_AGENTS/deploy_agent.py" wire "$FOLDER"
    ;;
  status | removes | down)
    # No wiring written yet (a folder copied, its state brought in): wired now, where its platform is there.
    [ -f "$HERE/wiring.env" ] || python3 "$DEPLOY_AGENTS/deploy_agent.py" wire "$FOLDER" >/dev/null 2>&1 || true
    if [ ! -f "$HERE/wiring.env" ]; then
      [ "$STEP" = removes ] || echo "Nothing of it made here: never up (bin/up.sh makes it)"
      exit 0
    fi
    ;;
  *) echo "Not a step: $STEP" >&2; exit 1 ;;
esac

# shellcheck source=/dev/null
. "$HERE/wiring.env"
# shellcheck source=/dev/null
. "$DEPLOY_AGENTS/places/$PLACE.sh"

# A model key from the environment (its name, $1), or typed where there's a terminal; nothing printed. deploy-ui's
# runs have none: there, its environment gives it.
typed_key() {
  local typed="${!1:-}"
  if [ -z "$typed" ]; then
    if ! { : </dev/tty; } 2>/dev/null; then
      echo "No $1: set it in the environment (deploy-ui's: started with it), or run this in a terminal" >&2
      return 1
    fi
    read -rsp "$AGENT's model key ($1): " typed </dev/tty
    echo >/dev/tty
  fi
  [ -n "$typed" ] || { echo "No $1 given" >&2; return 1; }
  printf '%s' "$typed"
}

"$STEP" "$@"
