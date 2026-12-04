#!/usr/bin/env bash
# status: the agent what of it is up. The same in every agent's folder: a step of deploy-agents/agent.sh.
set -euo pipefail
# shellcheck source=/dev/null
. "$(cd "$(dirname "$0")/../.." && pwd)/agent.sh" status "$@"
