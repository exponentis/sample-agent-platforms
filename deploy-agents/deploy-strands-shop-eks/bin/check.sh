#!/usr/bin/env bash
# check: the agent checked as a caller uses it. The same in every agent's folder: a step of deploy-agents/agent.sh.
set -euo pipefail
# shellcheck source=/dev/null
. "$(cd "$(dirname "$0")/../.." && pwd)/agent.sh" check "$@"
