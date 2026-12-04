#!/usr/bin/env bash
# up: the agent made and started (again: brought up to date), then checked. The same in every agent's folder: a step of deploy-agents/agent.sh.
set -euo pipefail
# shellcheck source=/dev/null
. "$(cd "$(dirname "$0")/../.." && pwd)/agent.sh" up "$@"
