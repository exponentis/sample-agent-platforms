#!/usr/bin/env bash
# What bin/down.sh takes away, one line each (Terraform's data sources, read alone, left out),
# where it is first (cluster, platform, identity, foundation); nothing when nothing's up. Read by a page that
# confirms a down before it runs (deploy-ui), or by you.
#
#   bin/removes.sh          what bin/down.sh takes away
#   bin/removes.sh --all    what bin/down.sh --all takes away
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need aws terraform kubectl
all=0
case "${1:-}" in
  --all) all=1 ;;
  "") ;;
  *) echo "bin/removes.sh [--all]" >&2; exit 1 ;;
esac

if kubeconfig; then
  kubectl get deployment,service,secret,persistentvolumeclaim --namespace default \
    --selector "app.kubernetes.io/part-of=$PREFIX" --output name | sed 's/^/cluster      /'
  if kubectl get namespace "$PREFIX-sandbox" >/dev/null 2>&1; then
    sandboxes="$(kubectl get sandboxes --namespace "$PREFIX-sandbox" --output name 2>/dev/null | grep -c . || true)"
    echo "cluster      namespace/$PREFIX-sandbox, with its $sandboxes sandboxes and their volumes"
  fi
  kubectl get validatingadmissionpolicybinding,validatingadmissionpolicy \
    --selector "app.kubernetes.io/part-of=$PREFIX" --output name | sed 's/^/cluster      /'
fi
stacks=(platform)
if [ "$all" = 1 ]; then
  [ "$IDENTITY" = own ] || stacks+=(identity)
  stacks+=(foundation)
fi
for stack in "${stacks[@]}"; do
  if made "$stack"; then tf "$stack" state list | sed "/^data\./d" | sed "s/^/$(printf '%-12s' "$stack") /"; fi
done
[ ! -f "$SETTINGS" ] || echo "file         platform.env"
