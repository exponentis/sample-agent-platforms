#!/usr/bin/env bash
# The platform checked as an agent uses it. First its settings (platform.env, the contract's platform side): no secret's
# value in them; the audience's clients the user pool's, and the test person pat signing in (with Cognito); read as the
# contract reads them and checked against what's there from stock's pod, where agents run (bin/platform_check.py),
# Postgres woken first by the Data API as its admin; each S3 store's bucket there; the agents' repository there and the
# bucket's expiry rules those the settings give. Then stock: a token of the agents' client from the issuer (client
# credentials, scope stock/call), then, in stock's pod, a call with no token refused (401), stock_level S-1 called and
# caller asked (bin/mcp_check.py, the token on its stdin). The bucket: an object written, read and deleted under check/
# by a pod running as the default service account (the AWS CLI's image, the role Pod Identity gives it).
# A session's sandbox: a Sandbox made from the template as an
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
[ -f "$SETTINGS" ] || { echo "No settings: $SETTINGS is written by bin/up.sh" >&2; exit 1; }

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
if grep -qF -- "$(secret)" "$SETTINGS"; then echo "platform.env holds a secret's value" >&2; exit 1; fi
if [ "$IDENTITY" = cognito ]; then
  for client in $(setting IDENTITY__AUDIENCE | tr ',' ' '); do
    aws cognito-idp describe-user-pool-client --user-pool-id "$(tf identity output -raw user_pool_id)" \
        --client-id "$client" --query UserPoolClient.ClientId --output text >/dev/null \
      || { echo "IDENTITY__AUDIENCE: $client isn't a client of the user pool" >&2; exit 1; }
  done
  echo "IDENTITY__AUDIENCE: the people's client and the tests', of the user pool"
fi
# The test person's token (with Cognito; none with your own provider), checked by the checker as an agent checks it.
person="$(person_token)"
[ "$IDENTITY" != cognito ] || [ -n "$person" ] || { echo "pat: no token by the tests' client" >&2; exit 1; }
# Postgres woken first, so the settings' check reaches it: the Data API as the admin (a paused cluster answers that
# it's resuming: asked again, 3 minutes at most). Its 5432 is then reached from stock's pod by the settings' check.
tf foundation init -input=false >/dev/null
database="$(tf foundation output -raw database_cluster)"
answered=""
for _ in $(seq 18); do
  if answered="$(aws rds-data execute-statement --resource-arn "$database" --database postgres --sql "select 1" \
      --secret-arn "$(tf foundation output -raw database_secret)" --query 'records[0][0].longValue' --output text \
      2>&1)"; then break; fi
  sleep 10
done
[ "$answered" = 1 ] || { echo "Postgres didn't answer \"select 1\" by the Data API: $answered" >&2; exit 1; }
echo "postgres: answers its admin by the Data API"
{ printf '%s\n' "$person"; cat "$SETTINGS"; } | kubectl exec -i deploy/stock -- python -I -c "$(cat "$ROOT/bin/platform_check.py")"
while read -r bucket; do
  aws s3api head-bucket --bucket "$bucket" >/dev/null || { echo "No bucket $bucket" >&2; exit 1; }
  echo "The bucket $bucket: there"
done < <(sed -n 's#^STORES__[A-Z]*__S3=s3://##p' "$SETTINGS" | sort -u)
registry_and_expiry || exit 1

token_endpoint="$(curl -fsS "${issuer%/}/.well-known/openid-configuration" \
  | grep -o '"token_endpoint" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token_endpoint" ] || { echo "The issuer's metadata has no token_endpoint" >&2; exit 1; }
token="$(printf 'user = "%s:%s"\n' "$client_id" "$(secret)" \
  | curl -fsS -K - -d grant_type=client_credentials -d "scope=$(setting TOOLS__STOCK__SCOPE)" "$token_endpoint" \
  | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token" ] || { echo "No token for the agents' client" >&2; exit 1; }
echo "A token for the agents' client, from $issuer"

printf '%s\n' "$token" | kubectl exec -i deploy/stock -- python -c "$(cat "$ROOT/bin/mcp_check.py")"
unset token

# The bucket, as a pod of the default service account reaches it: by its role, through Pod Identity.
bucket="$(tf foundation output -raw bucket)"
key="check/$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
kubectl run "check-s3-${key#check/}" --rm -i --quiet --restart=Never --namespace default \
    --image public.ecr.aws/aws-cli/aws-cli:2.42.1 --pod-running-timeout=300s \
    --labels "app.kubernetes.io/part-of=$PREFIX" --env "AWS_REGION=$AWS_REGION" \
    --command -- sh -c 'set -eu; echo kept > /tmp/in
      aws s3api put-object --bucket "$0" --key "$1" --body /tmp/in > /dev/null
      aws s3api get-object --bucket "$0" --key "$1" /tmp/out > /dev/null
      aws s3api delete-object --bucket "$0" --key "$1" > /dev/null
      [ "$(cat /tmp/out)" = kept ]' "$bucket" "$key" </dev/null \
  || { echo "The bucket $bucket: not written, read and deleted from a pod (the default service account's role)" >&2; exit 1; }
echo "bucket: s3://$bucket written, read and deleted from a pod"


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
