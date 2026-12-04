#!/usr/bin/env bash
# An agent's image, built from agents/<agent>/ and agent-server/ (container/Dockerfile's `agent` stage), for its
# framework and Python as its agent.env says (BUILD__FRAMEWORK, BUILD__PYTHON), tagged <agent>:local; or the `base`
# stage alone, an agent's framework and Python with nothing of the agent, for its framework's tests (--base <agent>),
# tagged agent-server-tests:<framework>.
#
#   agent-server/container/build.sh strands-shop [--platform linux/arm64] [--tag <image>]
#   agent-server/container/build.sh --base openhands-shop
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DOCKERFILE="$ROOT/agent-server/container/Dockerfile"
value() { sed -n "s/^$1=//p" "$2" | sed 's/[[:space:]]*#.*$//; s/[[:space:]]*$//' | tail -1; }

base=""
if [ "${1:-}" = --base ]; then
  base=yes
  shift
fi
agent="${1:?an agent: agents/<agent>/}"
shift
env="$ROOT/agents/$agent/agent.env"
[ -f "$env" ] || { echo "No agents/$agent/agent.env" >&2; exit 1; }
framework="$(value BUILD__FRAMEWORK "$env")"
python="$(value BUILD__PYTHON "$env")"
[ -n "$framework" ] || { echo "agents/$agent/agent.env: BUILD__FRAMEWORK isn't set" >&2; exit 1; }
[ -f "$ROOT/agent-server/adapters/$framework/requirements.txt" ] || { echo "No adapter for $framework" >&2; exit 1; }
if [ -n "$base" ]; then
  docker build --quiet --file "$DOCKERFILE" --target base --build-arg "FRAMEWORK=$framework" \
    ${python:+--build-arg "PYTHON=$python"} --tag "agent-server-tests:$framework" "$ROOT" >/dev/null
  echo "agent-server-tests:$framework"
  exit
fi
tag="$agent:local"
extra=()
while [ $# -gt 0 ]; do
  case "$1" in
    --tag) tag="${2:?--tag <image>}"; shift 2 ;;
    --platform) extra+=(--platform "${2:?--platform <os/arch>}"); shift 2 ;;
    *) echo "Unknown: $1" >&2; exit 1 ;;
  esac
done
docker build --quiet --file "$DOCKERFILE" --target agent --build-arg "FRAMEWORK=$framework" \
  ${python:+--build-arg "PYTHON=$python"} --build-arg "AGENT=$agent" ${extra[@]+"${extra[@]}"} --tag "$tag" "$ROOT" >/dev/null
echo "$tag"
