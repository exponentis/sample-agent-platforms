#!/usr/bin/env bash
# removes: the agent what down.sh (--all) would remove, one line each. The same in every agent's folder: a step of deploy-agents/agent.sh.
set -euo pipefail
# shellcheck source=/dev/null
. "$(cd "$(dirname "$0")/../.." && pwd)/agent.sh" removes "$@"
