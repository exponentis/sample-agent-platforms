#!/usr/bin/env bash
# The server's tests, in Docker: a framework's base image (container/build.sh --base, its sample agent's framework and
# Python: AGENT, strands-shop unless set), the repository mounted. The tests of the framework installed run; the
# other's are skipped (tests/conftest.py).
#
#   agent-server/tests/run.sh                            # Strands' and the common tests, scripted, no network
#   AGENT=openhands-shop agent-server/tests/run.sh       # OpenHands' and the common tests
#   agent-server/tests/run.sh -m live                    # on a real model (AGENT_MODEL), its key from agent-server/.env
#   agent-server/tests/run.sh ruff check .               # any command, in agent-server/
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
image="$("$ROOT/agent-server/container/build.sh" --base "${AGENT:-strands-shop}" | tail -1)"
network=(--network none)
command=(pytest -q -p no:cacheprovider)
case "${1:-}" in
  -m) [ "${2:-}" = live ] && network=(); command+=("$@") ;;
  "") ;;
  *) command=("$@") ;;
esac
exec docker run --rm ${network[@]+"${network[@]}"} --volume "$ROOT:/work" --workdir /work/agent-server \
  ${AGENT_MODEL:+--env AGENT_MODEL} --user "$(id -u):$(id -g)" --env HOME=/tmp "$image" "${command[@]}"
