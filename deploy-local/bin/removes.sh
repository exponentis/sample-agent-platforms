#!/usr/bin/env bash
# What bin/down.sh takes away, one line each, its kind first; nothing when nothing's up. Without --all the data
# stays: the sandboxes are stopped, not removed. Read by a page that confirms a down before it runs (deploy-ui), or
# by you.
#
#   bin/removes.sh          what bin/down.sh takes away
#   bin/removes.sh --all    what bin/down.sh --all takes away
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker
all=0
case "${1:-}" in
  --all) all=1 ;;
  "") ;;
  *) echo "bin/removes.sh [--all]" >&2; exit 1 ;;
esac

made || exit 0
label="agent-platform.sandboxes=$NAME-sandbox"
docker ps --all --filter "label=$label" --format '{{.Names}}' \
  | sed "s/^/sandbox      /; s/\$/$([ "$all" = 1 ] && echo ', removed' || echo ', stopped')/"
docker ps --all --filter "label=com.docker.compose.project=$NAME" --format '{{.Names}}' | sed 's/^/container    /'
[ ! -f "$SETTINGS" ] || echo "file         platform.env"
if [ "$all" = 1 ]; then
  { docker volume ls --quiet --filter "label=com.docker.compose.project=$NAME"
    docker volume ls --quiet --filter "label=$label"; } | sed 's/^/volume       /'
  docker network ls --quiet --filter "name=^${NAME}_sandbox\$" --format '{{.Name}}' | sed 's/^/network      /'
fi
