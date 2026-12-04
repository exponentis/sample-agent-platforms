#!/usr/bin/env bash
# The AgentCore platform down: the gateway, its policies, the credential provider, the runtime and the NAT gateway;
# its settings (platform.env) with it.
# The foundation and the identity provider stay, unless --all.
#
#   bin/down.sh          the platform alone (Postgres stays, paused; the bucket stays)
#   bin/down.sh --all    the identity provider and the foundation too: the image, the user pool, the bucket and all
#                        in it, the network, and Postgres with every agent's database (no snapshot kept)
#
# An agent's runtime in the VPC keeps network interfaces in the private subnets: take the agents down first, or the
# foundation's destroy fails on a subnet or a group still in use.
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
  step "The runtime, the gateway, the NAT gateway and what's around them"
  platform_vars
  tf platform destroy -input=false -auto-approve
fi
# The settings say what's up: gone with it, written again by the next up.
rm -f "$SETTINGS"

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
