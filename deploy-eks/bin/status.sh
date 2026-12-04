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

if made foundation; then
  echo
  echo "The bucket: $(tf foundation output -raw bucket 2>/dev/null || echo none)"
  cluster="$(tf foundation output -raw database_cluster 2>/dev/null || true)"
  if [ -n "$cluster" ]; then
    echo "Postgres:   $(tf foundation output -raw database_host), $(aws rds describe-db-clusters \
      --db-cluster-identifier "$cluster" --query 'DBClusters[0].[Status,ServerlessV2ScalingConfiguration.MinCapacity]' \
      --output text 2>/dev/null | awk '{print $1 ", from " $2 " ACU"}' || echo unknown)"
  else
    echo "Postgres:   none"
  fi
fi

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
