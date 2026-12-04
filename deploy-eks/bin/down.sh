#!/usr/bin/env bash
# The EKS platform down: what runs in the cluster, then the cluster and what's around it, its settings
# (platform.env) with it. The foundation and the identity provider stay, unless --all.
#
#   bin/down.sh          the platform alone (the next up takes some 15 minutes again)
#   bin/down.sh --all    the identity provider and the foundation too: the images, the user pool, the bucket and
#                        all in it, and Postgres with every agent's database (no snapshot kept)
#
# Refused while anything but the platform runs in the cluster's default namespace, or anything runs in the agents'
# namespace: take the agents down first.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need aws terraform kubectl
all=0
case "${1:-}" in
  --all) all=1 ;;
  "") ;;
  *) echo "bin/down.sh [--all]" >&2; exit 1 ;;
esac
start=$(date +%s)

if kubeconfig; then
  step "What runs in the cluster"
  others="$(kubectl get deployments --namespace default --output \
    jsonpath='{range .items[*]}{.metadata.name}{"|"}{.metadata.labels.app\.kubernetes\.io/part-of}{"\n"}{end}' \
    | awk -F'|' -v mine="$PREFIX" '$2 != mine {print $1}')"
  others="$others$(kubectl get deployments --namespace agents --ignore-not-found --output \
    jsonpath='{range .items[*]}{"\n"}agents/{.metadata.name}{end}')"
  others="$(printf '%s\n' "$others" | sed '/^$/d')"
  if [ -n "$others" ]; then
    echo "Refused: these aren't the platform's; take them down first:" >&2
    echo "$others" >&2
    exit 1
  fi
  kubectl delete deployment,service,secret,persistentvolumeclaim --namespace default \
    --selector "app.kubernetes.io/part-of=$PREFIX" --ignore-not-found --wait
  # The sessions' sandboxes and their claims (their EBS volumes) go with their namespace.
  kubectl delete namespace "$PREFIX-sandbox" --ignore-not-found --wait
  kubectl delete namespace agents --ignore-not-found --wait
  kubectl delete validatingadmissionpolicybinding,validatingadmissionpolicy \
    --selector "app.kubernetes.io/part-of=$PREFIX" --ignore-not-found
fi

if made platform; then
  step "The cluster and what's around it (some 5-10 minutes)"
  platform_vars
  tf platform init -input=false >/dev/null
  tf platform destroy -input=false -auto-approve
fi
rm -f "$KUBECONFIG"
# The settings say what's up: gone with it, written again by the next up.
rm -f "$SETTINGS"

if [ "$all" = 1 ]; then
  if [ "$IDENTITY" = cognito ] && made identity; then
    step "The identity provider"
    tf identity init -input=false >/dev/null
    tf identity destroy -input=false -auto-approve
  fi
  if made foundation; then
    step "The foundation"
    tf foundation init -input=false >/dev/null
    # The network interfaces EKS made are released some minutes after the cluster: a subnet still in use fails
    # its deletion. Running down.sh --all again finishes it.
    tf foundation destroy -input=false -auto-approve
  fi
  echo "The sandbox's keys stay in $KEYS: delete them yourself once nothing needs them."
fi

echo
echo "Down ($(( $(date +%s) - start )) s)."
