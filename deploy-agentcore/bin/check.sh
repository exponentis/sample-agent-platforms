#!/usr/bin/env bash
# The platform checked. First its settings (platform.env, the contract's platform side): no secret's value in them; the
# audience's clients the user pool's, and the test person pat signing in (with Cognito); read as the contract reads them
# and checked against what's there (bin/platform_check.py, in a local build of stock's image: its addresses are public);
# each S3 store's bucket there; the agents' repository there and the bucket's expiry rules those the settings give;
# Postgres's host the cluster's; AgentCore's telemetry on where the settings say so. Then, at the settings' addresses,
# stock called as an agent calls it: a token of the agents' client (the client credentials grant, scope stock/call),
# then stock's tools listed and one called (stock_level S-1: "S-1: 4 in stock"), through AgentCore Runtime. Then, from
# this machine: the bucket there and no part of it public, and Postgres answering "select 1" as its admin by the Data
# API (which wakes it where it's paused). Neither the secret nor the token is printed or put on a command line. Not
# checked: Postgres reached on 5432 from a runtime in the VPC, which needs an agent deployed there.
#
#   bin/check.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need terraform curl aws docker
[ -f "$SETTINGS" ] || { echo "No settings: $SETTINGS is written by bin/up.sh" >&2; exit 1; }
identity_vars

secret="$(agents_secret)"
if grep -qF -- "$secret" "$SETTINGS"; then echo "platform.env holds a secret's value" >&2; exit 1; fi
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
docker build --quiet --tag "$NAME-stock:check" "$ROOT/images/stock" >/dev/null
{ printf '%s\n' "$person"; cat "$SETTINGS"; } | docker run --rm -i --volume "$ROOT/bin/platform_check.py:/check.py:ro" \
  --env NOT_REACHED=DATABASE__ENDPOINT --entrypoint python "$NAME-stock:check" -I /check.py
while read -r bucket; do
  aws s3api head-bucket --bucket "$bucket" >/dev/null || { echo "No bucket $bucket" >&2; exit 1; }
  echo "The bucket $bucket: there"
done < <(sed -n 's#^STORES__[A-Z]*__S3=s3://##p' "$SETTINGS" | sort -u)
registry_and_expiry || exit 1
# Postgres is in the VPC, out of this machine's reach: its host the cluster's, from RDS.
host="$(setting DATABASE__ENDPOINT)"
host="${host#postgresql://}"
host="${host%%:*}"
[ "$(aws rds describe-db-clusters --db-cluster-identifier "$NAME-postgres" --query 'DBClusters[0].Endpoint' \
    --output text)" = "$host" ] || { echo "DATABASE__ENDPOINT: $host isn't the cluster $NAME-postgres's" >&2; exit 1; }
echo "DATABASE__ENDPOINT: the cluster $NAME-postgres's (reached by the Data API below)"
if [ "$(setting TELEMETRY__ENDPOINT)" = runtime ]; then
  [ "$(aws xray get-trace-segment-destination --output text --query '[Destination,Status]' | tr -s '[:space:]' ' ')" \
    = "CloudWatchLogs ACTIVE " ] || { echo "TELEMETRY__ENDPOINT=runtime: Transaction Search isn't on" >&2; exit 1; }
  echo "TELEMETRY__ENDPOINT=runtime: Transaction Search on, AgentCore's traces to CloudWatch"
fi
url="$(setting TOOLS__STOCK__URL)"

token_endpoint="$(curl -fsS "${ISSUER%/}/.well-known/openid-configuration" \
  | grep -o '"token_endpoint" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token_endpoint" ] || { echo "The issuer's metadata has no token_endpoint" >&2; exit 1; }

token="$(printf 'user = "%s:%s"\n' "$AGENTS_CLIENT_ID" "$secret" \
  | curl -fsS -K - -d grant_type=client_credentials -d "scope=$(setting TOOLS__STOCK__SCOPE)" "$token_endpoint" \
  | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
unset secret
[ -n "$token" ] || { echo "No token for the agents' client" >&2; exit 1; }

session="check-$(date +%s)-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')" # AgentCore asks for 33 characters or more
call() { # one MCP request to stock, its answer printed
  printf 'header = "Authorization: Bearer %s"\n' "$token" \
    | curl -sS -K - -X POST "$url" -H 'Content-Type: application/json' \
        -H 'Accept: application/json, text/event-stream' \
        -H "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id: $session" -d "$1"
}

listed="$(call '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}')"
if ! grep -q '"stock_level"' <<<"$listed"; then
  echo "stock listed no stock_level; it answered:" >&2
  echo "$listed" | head -c 600 >&2
  echo >&2
  exit 1
fi
echo "Tools listed: $(grep -o '"name" *: *"[a-z_]*"' <<<"$listed" | sed 's/.*"\([a-z_]*\)"$/\1/' | sort -u | tr '\n' ' ')"

called="$(call '{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "stock_level", "arguments": {"sku": "S-1"}}}')"
if ! grep -q 'S-1: 4 in stock' <<<"$called"; then
  echo "stock_level S-1 didn't answer \"S-1: 4 in stock\"; it answered:" >&2
  echo "$called" | head -c 600 >&2
  echo >&2
  exit 1
fi
echo "stock_level S-1: S-1: 4 in stock"

# The bucket and Postgres, from this machine (stock uses neither; an agent's runtime reaches them by its own role
# and, for Postgres, from the VPC).
tf foundation init -input=false >/dev/null
bucket="$(tf foundation output -raw bucket)"
blocked="$(aws s3api get-public-access-block --bucket "$bucket" --output text \
  --query 'PublicAccessBlockConfiguration.[BlockPublicAcls,IgnorePublicAcls,BlockPublicPolicy,RestrictPublicBuckets]')"
[ "$(tr -d '[:space:]' <<<"$blocked")" = TrueTrueTrueTrue ] \
  || { echo "The bucket $bucket: public access isn't blocked ($blocked)" >&2; exit 1; }
echo "bucket: s3://$bucket, nothing of it public"

# A paused cluster answers that it's resuming: asked again, 3 minutes at most.
database="$(tf foundation output -raw database_cluster)"
answered=""
for _ in $(seq 18); do
  if answered="$(aws rds-data execute-statement --resource-arn "$database" --database postgres --sql "select 1" \
      --secret-arn "$(tf foundation output -raw database_secret)" --query 'records[0][0].longValue' --output text \
      2>&1)"; then break; fi
  sleep 10
done
[ "$answered" = 1 ] || { echo "Postgres didn't answer \"select 1\" by the Data API: $answered" >&2; exit 1; }
echo "postgres: $(tf foundation output -raw database_host) answers its admin by the Data API"
