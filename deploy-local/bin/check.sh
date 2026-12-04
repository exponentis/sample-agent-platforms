#!/usr/bin/env bash
# The platform checked. First its settings (platform.env, the contract's platform side): no secret's value in them;
# read as the contract reads them and checked against what's there, from the platform's network, as an agent reaches
# it (bin/platform_check.py, given a person's token of the tests' client); each S3 store's bucket made. Then stock
# called as an agent calls it: a token of the agents' client from the identity provider (client credentials, scope
# stock/call), then, inside the platform's network, a call with no token refused, stock_level S-1 called and caller
# asked (bin/mcp_check.py, in stock's container, the token on its stdin); then a session's sandbox made by the maker,
# reached by ssh (its host key checked) and removed (bin/sandbox_check.sh). Stock's and the sandboxes' addresses are
# the settings'. Neither secret nor token is printed or put on a command line.
#
#   bin/check.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker curl
made || { echo "Not up: no secrets in $KEYS_DIR" >&2; exit 1; }
[ -f "$SETTINGS" ] || { echo "No settings: $SETTINGS is written by bin/up.sh" >&2; exit 1; }
secrets

# A token from the issuer: the secret part of the request on stdin (curl's config), the rest as arguments.
token() {
  curl -fsS -K - "$@" "$ISSUER/protocol/openid-connect/token" \
    | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/'
}

for value in "$POSTGRES_PASSWORD" "$IDENTITY_ADMIN_PASSWORD" "$AGENTS_SECRET" "$USER_PASSWORD" "$S3_SECRET" \
             "$SANDBOX_MAKER_KEY"; do
  if grep -qF -- "$value" "$SETTINGS"; then echo "platform.env holds a secret's value" >&2; exit 1; fi
done
network="$(setting PLATFORM__NETWORK)"
docker network inspect "$network" >/dev/null 2>&1 || { echo "PLATFORM__NETWORK: no network $network" >&2; exit 1; }
person="$(printf 'data = "password=%s"\n' "$USER_PASSWORD" \
  | token -d grant_type=password -d "client_id=$NAME-tests" -d username=pat)"
[ -n "$person" ] || { echo "No token for pat from the tests' client" >&2; exit 1; }
{ printf '%s\n' "$person"; cat "$SETTINGS"; } | docker run --rm -i --network "$network" \
  --volume "$ROOT/bin/platform_check.py:/check.py:ro" --entrypoint python "$NAME-stock:local" -I /check.py
buckets="$(compose exec -T objects weed shell <<<"s3.bucket.list")"
while read -r bucket; do
  grep -q "^  ${bucket}[[:space:]]" <<<"$buckets" || { echo "No bucket $bucket" >&2; exit 1; }
  echo "The bucket $bucket: made"
done < <(sed -n 's#^STORES__[A-Z]*__S3=s3://##p' "$SETTINGS" | sort -u)

agents="$(printf 'user = "%s:%s"\n' "$(setting TOOLS__STOCK__CLIENT)" "$AGENTS_SECRET" \
  | token -d grant_type=client_credentials -d "scope=$(setting TOOLS__STOCK__SCOPE)")"
[ -n "$agents" ] || { echo "No token for the agents' client" >&2; exit 1; }
echo "A token for the agents' client, from $ISSUER"
printf '%s\n' "$agents" | compose exec -T stock python -c "$(cat "$ROOT/bin/mcp_check.py")"

docker run --rm --network "$(setting SANDBOXES__NETWORK)" --env SANDBOX_MAKER_KEY \
  --env "SANDBOX_URL=$(setting SANDBOXES__URL)" --env "SESSION=s-$(openssl rand -hex 16)" \
  --volume "$KEYS_DIR/sandbox_agents:/key:ro" --volume "$KEYS_DIR/sandbox_host.pub:/host.pub:ro" \
  --volume "$ROOT/bin/sandbox_check.sh:/check.sh:ro" --entrypoint sh "$NAME-sandbox:local" /check.sh
