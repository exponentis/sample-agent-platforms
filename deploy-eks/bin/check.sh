#!/usr/bin/env bash
# The platform checked as an agent uses it. stock: a token of the agents' client from the issuer (client credentials,
# scope stock/call), then, in stock's pod, a call with no token refused (401), stock_level S-1 called and caller
# asked (bin/mcp_check.py, the token on its stdin). A session's sandbox: a Sandbox made from the template as an
# agent's run makes one, waited on till ready, reached by ssh from a pod in the default namespace with the agents'
# key (its host key checked), then deleted with its volume. Neither secret nor token nor key is printed or put on a
# command line.
#
#   bin/check.sh
# With IDENTITY=own: AGENTS_CLIENT_ID in deploy.env; the secret from AGENTS_CLIENT_SECRET in the shell, else asked.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need terraform kubectl curl aws od
kubeconfig || { echo "Not up: no cluster $PREFIX" >&2; exit 1; }

if [ "$IDENTITY" = cognito ]; then
  tf identity init -input=false >/dev/null
  issuer="$(tf identity output -raw issuer)"
  client_id="$(tf identity output -raw agents_client_id)"
else
  issuer="$ISSUER"
  client_id="${AGENTS_CLIENT_ID:?deploy.env: AGENTS_CLIENT_ID, with IDENTITY=own, for the check}"
fi
secret() { # the agents' client secret
  if [ "$IDENTITY" = cognito ]; then
    tf identity output -raw agents_client_secret
  elif [ -n "${AGENTS_CLIENT_SECRET:-}" ]; then
    printf '%s' "$AGENTS_CLIENT_SECRET"
  else
    local typed
    read -rsp "The agents' client secret: " typed </dev/tty
    echo >/dev/tty
    printf '%s' "$typed"
  fi
}
token_endpoint="$(curl -fsS "${issuer%/}/.well-known/openid-configuration" \
  | grep -o '"token_endpoint" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token_endpoint" ] || { echo "The issuer's metadata has no token_endpoint" >&2; exit 1; }
token="$(printf 'user = "%s:%s"\n' "$client_id" "$(secret)" \
  | curl -fsS -K - -d grant_type=client_credentials -d scope=stock/call "$token_endpoint" \
  | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token" ] || { echo "No token for the agents' client" >&2; exit 1; }
echo "A token for the agents' client, from $issuer"

printf '%s\n' "$token" | kubectl exec -i deploy/stock -- python -c "$(cat "$ROOT/bin/mcp_check.py")"
unset token

# A session's sandbox, as the platform's agents make one (agent_platform's kubernetes.py): the template's pod, claims
# and service, which the cluster's admission policy holds it to.
namespace="$PREFIX-sandbox"
name="s-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
template() { kubectl get sandboxtemplate sandbox --namespace "$namespace" --output "jsonpath={.spec.$1}"; }
removed() {
  kubectl delete sandbox "$name" --namespace "$namespace" --cascade=foreground --wait --ignore-not-found \
    --timeout=300s >/dev/null
}
trap removed EXIT
printf '{"apiVersion": "agents.x-k8s.io/v1beta1", "kind": "Sandbox", "metadata": {"name": "%s", "labels": {"app.kubernetes.io/part-of": "%s"}}, "spec": {"podTemplate": %s, "volumeClaimTemplates": %s, "service": %s, "operatingMode": "Running", "shutdownPolicy": "Retain"}}' \
    "$name" "$PREFIX" "$(template podTemplate)" "$(template volumeClaimTemplates)" "$(template service)" \
  | kubectl create --namespace "$namespace" --filename - >/dev/null
kubectl wait sandbox "$name" --namespace "$namespace" --for=condition=Ready --timeout=300s >/dev/null
host="$(kubectl get sandbox "$name" --namespace "$namespace" --output 'jsonpath={.status.serviceFQDN}')"
[ -n "$host" ] || { echo "The sandbox $name is ready with no address" >&2; exit 1; }
echo "sandbox: $name ready at $host"

# From the default namespace (the sandboxes let ssh in from there alone), in a pod of the sandbox image: the agents'
# key and the host's line for known_hosts on its stdin, the key base64 on one line.
image="$(template 'podTemplate.spec.containers[0].image')"
{ base64 < "$KEYS/sandbox_agents" | tr -d '\n'; echo; printf '%s %s\n' "$host" "$(cut -d' ' -f1,2 "$KEYS/sandbox_host.pub")"; } \
  | kubectl run "check-$name" --rm -i --quiet --restart=Never --namespace default --image "$image" \
      --labels "app.kubernetes.io/part-of=$PREFIX" --pod-running-timeout=300s \
      --overrides '{"apiVersion": "v1", "spec": {"automountServiceAccountToken": false, "enableServiceLinks": false}}' \
      --command -- sh -c 'set -eu; umask 077; read -r key; read -r known; printf "%s\n" "$key" | base64 -d > /tmp/key
        printf "%s\n" "$known" > /tmp/known_hosts; host="${known%% *}"
        ssh -i /tmp/key -o UserKnownHostsFile=/tmp/known_hosts -o StrictHostKeyChecking=yes -o BatchMode=yes \
          "agent@$host" '\''echo "sandbox: $(whoami) in $(pwd), /workspace $(stat -c %U /workspace)"'\'''
removed
trap - EXIT
echo "sandbox: removed"
