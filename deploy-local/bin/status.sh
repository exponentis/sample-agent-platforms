#!/usr/bin/env bash
# What's up: the services and their health, and the sessions' sandboxes.
#
#   bin/status.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker
made || { echo "Not up: no secrets in $KEYS_DIR"; exit 0; }
secrets
compose ps --all --format 'table {{.Service}}\t{{.Status}}'
echo
echo "Sandboxes: $(docker ps --all --quiet --filter "label=agent-platform.sandboxes=$NAME-sandbox" | grep -c . || true)"
