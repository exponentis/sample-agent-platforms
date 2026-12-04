#!/usr/bin/env bash
# The AgentCore platform down: the gateway, its policies, the credential provider and the runtime. The foundation and
# the identity provider stay, unless --all.
#
#   bin/down.sh          the platform alone
#   bin/down.sh --all    the identity provider and the foundation too: the images and the user pool with them
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need terraform
all=0
case "${1:-}" in
  --all) all=1 ;;
  "") ;;
  *) echo "bin/down.sh [--all]" >&2; exit 1 ;;
esac
start=$(date +%s)

if made platform; then
  step "The runtime, the gateway and what's around them"
  platform_vars
  tf platform destroy -input=false -auto-approve
fi

if [ "$all" = 1 ]; then
  if [ "$IDENTITY" = cognito ] && made identity; then
    step "The identity provider"
    tf identity destroy -input=false -auto-approve
  fi
  if made foundation; then
    step "The foundation"
    tf foundation destroy -input=false -auto-approve
  fi
fi

echo
echo "Down ($(( $(date +%s) - start )) s)."
