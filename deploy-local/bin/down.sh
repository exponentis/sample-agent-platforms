#!/usr/bin/env bash
# The platform down on this machine, its settings (platform.env) with it. Its data stays (the volumes: Postgres, S3,
# the identity provider; the sandboxes, stopped, with their files), unless --all.
#
#   bin/down.sh          the services stopped and removed; the data kept, the next up has it
#   bin/down.sh --all    the data too: the volumes, the sessions' sandboxes and theirs, the sandboxes' network
#
# The secrets in KEYS_DIR stay for you to delete: the realm and S3's identity are made from them again by the next up.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker
all=0
case "${1:-}" in
  --all) all=1 ;;
  "") ;;
  *) echo "bin/down.sh [--all]" >&2; exit 1 ;;
esac

made || { echo "Nothing to take down: no secrets in $KEYS_DIR"; exit 0; }
secrets
label="agent-platform.sandboxes=$NAME-sandbox"

step "The sessions' sandboxes"
sandboxes="$(docker ps --all --quiet --filter "label=$label")"
if [ -n "$sandboxes" ]; then
  # shellcheck disable=SC2086  # one id a word
  if [ "$all" = 1 ]; then docker rm --force $sandboxes >/dev/null; else docker stop $sandboxes >/dev/null; fi
fi
echo "$(printf '%s' "$sandboxes" | grep -c . || true) $([ "$all" = 1 ] && echo removed || echo stopped)"

step "The services"
if [ "$all" = 1 ]; then
  compose down --volumes
  volumes="$(docker volume ls --quiet --filter "label=$label")"
  # shellcheck disable=SC2086  # one name a word
  [ -z "$volumes" ] || docker volume rm $volumes >/dev/null
  docker network rm "${NAME}_sandbox" >/dev/null 2>&1 || true
  echo "The data removed; the secrets stay in $KEYS_DIR"
else
  compose down
fi
# The settings say what's up: gone with it, written again by the next up.
rm -f "$SETTINGS"
echo "The settings, platform.env, removed"
