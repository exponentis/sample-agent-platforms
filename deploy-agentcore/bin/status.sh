#!/usr/bin/env bash
# What's up: each stack's resources, and the platform's addresses.
#
#   bin/status.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need terraform

for stack in foundation identity platform; do
  count=0
  if made "$stack"; then count="$(tf "$stack" state list | grep -c .)"; fi
  printf '%-11s %s\n' "$stack" "$([ "$count" -gt 0 ] && echo "$count resources" || echo "none")"
done
if made foundation; then
  echo
  echo "bucket:            $(tf foundation output -raw bucket 2>/dev/null || echo none)"
  echo "Postgres:          $(tf foundation output -raw database_host 2>/dev/null || echo none)"
fi
if made platform; then
  echo
  echo "stock (agents):    $(tf platform output -raw stock_url)"
  echo "gateway (people):  $(tf platform output -raw gateway_url)"
fi
