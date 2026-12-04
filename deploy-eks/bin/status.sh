#!/usr/bin/env bash
# What's up: each stack's resources, and, where the cluster is, what runs in it.
#
#   bin/status.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need aws terraform kubectl

for stack in foundation identity platform; do
  count=0
  if made "$stack"; then count="$(tf "$stack" state list | grep -c .)"; fi
  printf '%-11s %s\n' "$stack" "$([ "$count" -gt 0 ] && echo "$count resources" || echo "none")"
done

if kubeconfig; then
  echo
  kubectl get deployments --namespace default --selector "app.kubernetes.io/part-of=$PREFIX"
  echo
  kubectl get sandboxtemplates.extensions.agents.x-k8s.io --namespace "$PREFIX-sandbox" 2>/dev/null \
    || echo "No sandbox template"
  echo
  echo "The way in: $(tf platform output -raw way_in 2>/dev/null || echo none)"
else
  echo
  echo "No cluster $PREFIX"
fi
