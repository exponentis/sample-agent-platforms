#!/usr/bin/env bash
# down: the agent stopped (--all: its own pieces removed too; what it kept in the bucket stays). The same in every agent's folder: a step of deploy-agents/agent.sh.
set -euo pipefail
# shellcheck source=/dev/null
. "$(cd "$(dirname "$0")/../.." && pwd)/agent.sh" down "$@"
